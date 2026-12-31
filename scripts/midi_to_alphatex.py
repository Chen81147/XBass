#!/usr/bin/env python3
"""Convert a (mostly monophonic) bass MIDI file into alphaTex tablature.

This is a POC bridge, not the final fingerings engine:
  MIDI -> notes -> simple DP string/fret assignment -> alphaTex -> alphaTab (GP7)

Beyond notes and timing this also infers articulations from the performance
MIDI (all conservative: ambiguous cases stay plain notes):
  - hammer-on / pull-off: same string, small leap, and evidence the second
    note was not re-picked (overlap, or a clearly softer attack) -> {h}
  - slides: short pitch-glide runs collapse into one grace slide; two
    substantial notes with an off-grid arrival become a shift slide -> {sl}
  - ornaments: a very short note glued to a long main note -> grace beat {gr}
  - ghost / dead notes from the song's own velocity distribution -> {g} / {x}
Quantization runs on a 24-ticks-per-quarter timeline: straight songs snap to
the 16th grid while triplet/swing songs (detected from onset fit, overridable
with --feel) snap to the triplet-eighth grid and emit alphaTex {tu 3} beats.
Ornaments keep the finer 32nd / triplet-16th resolution so they survive.

Usage:
  uv run --python 3.11 --with mido python scripts/midi_to_alphatex.py \
      data/output/demo.mid -o data/output/demo.alphatex --title "Demo"
"""

from __future__ import annotations

import argparse
import bisect
import json
import math
import os
import sys
from collections import defaultdict, deque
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

DEFAULT_TIME_SIGNATURE = (4, 4)


def parse_time_signature(value) -> tuple[int, int] | None:
    """Parse "6/8" (or a {beats, unit} mapping); None if invalid/unsupported."""
    if isinstance(value, dict):
        num = value.get("beats")
        den = value.get("unit")
    else:
        text = str(value or "").strip().replace(" ", "")
        if "/" not in text:
            return None
        head, tail = text.split("/", 1)
        try:
            num, den = int(head), int(tail)
        except ValueError:
            return None
    try:
        num, den = int(num), int(den)
    except (TypeError, ValueError):
        return None
    if num <= 0 or den <= 0 or num > 16 or den > 32:
        return None
    # Every bar must map onto an integer number of 32nd-note units.
    if (num * 32) % den != 0:
        return None
    return num, den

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
    """Estimate the major or minor key of the bass line (best-effort).

    The Krumhansl-Schmuckler correlation alone tends to pull bass riffs toward
    the relative minor (a repeated minor third + fifth fits the minor profile
    too well). Blend it with scale fit and tonic/dominant triad evidence so a
    major key with a strong V chord (e.g. Eb major with Bb in the bass) is not
    misread as its relative minor.

    Bass lines also lean heavily on the tonic, which the triad terms alone can
    mistake for the fifth of the key a fourth above (e.g. a song in E major with
    mostly E/A/B/C# roots can score higher as A major because E appears in both
    A's tonic and dominant triads). Add the tonic duration share and a cadence
    bonus for a sustained final tonic note to break that tie toward the real
    tonic without losing the strong-V protection above.
    """
    if not notes:
        return MAJOR_KEYS[0]
    histogram = [0.0] * 12
    total = 0.0
    for note in notes:
        weight = max(0.05, note.end - note.start)
        histogram[note.pitch % 12] += weight
        total += weight
    if total <= 0:
        return MAJOR_KEYS[0]
    proportions = [weight / total for weight in histogram]
    last_note = notes[-1]
    last_pc = last_note.pitch % 12
    last_is_long = (last_note.end - last_note.start) >= 1.5

    best_key = MAJOR_KEYS[0]
    best_score = float("-inf")
    for key in KEY_OPTIONS:
        tonic = key[1]
        minor = key[3] == "minor"
        scale_degrees = (0, 2, 3, 5, 7, 8, 10) if minor else (0, 2, 4, 5, 7, 9, 11)
        third = 3 if minor else 4
        # Tonic triad (1-3-5) and dominant triad (5-7-2). The dominant's major
        # third is the harmonic-minor leading tone for minor keys.
        tonic_triad = (0, third, 7)
        dominant_triad = (7, 11, 2)
        scale_fit = sum(proportions[(tonic + degree) % 12] for degree in scale_degrees)
        tonic_fit = sum(proportions[(tonic + degree) % 12] for degree in tonic_triad)
        dominant_fit = sum(
            proportions[(tonic + degree) % 12] for degree in dominant_triad
        )
        source = _MINOR_PROFILE if minor else _MAJOR_PROFILE
        profile = [source[(pc - tonic) % 12] for pc in range(12)]
        cadence_bonus = 0.4 if (last_pc == tonic and last_is_long) else 0.0
        score = (
            _correlation(proportions, profile)
            + scale_fit
            + tonic_fit
            + dominant_fit
            + 1.2 * proportions[tonic]
            + cadence_bonus
        )
        if score > best_score:
            best_score = score
            best_key = key
    return best_key


def transpose_notes(notes: list[Note], semitones: int) -> list[Note]:
    if semitones == 0:
        return notes
    return [
        Note(
            note.start,
            note.end,
            note.pitch + semitones,
            note.velocity,
            note.gap,
            note.absorbed,
            note.grace,
            note.slide,
            note.hammer,
            note.slide_in,
            note.slide_out,
            raw_end=note.raw_end,
            tie_bleed=note.tie_bleed,
        )
        for note in notes
    ]


@dataclass
class Note:
    start: float  # seconds
    end: float
    pitch: int
    velocity: int
    # How this note relates to the previous one in the performance: seconds
    # between the previous note's end and this note's onset. Negative means
    # the next note started while the previous was still sounding - the
    # fingerprint of legato playing (hammer-on, pull-off, slide, tie).
    gap: float = 0.0
    # Articulation flags, filled by detect_articulations(). All conservative:
    # ambiguous cases stay plain notes.
    absorbed: bool = False  # merged away (tie merge / pitch-glide artefacts)
    grace: bool = False     # emitted as a grace beat glued to the next note
    slide: bool = False     # glide into the next note (alphaTex {sl})
    hammer: bool = False    # hammer-on / pull-off origin (alphaTex {h})
    slide_in: str | None = None   # "sib" (from below) / "sia" (from above)
    slide_out: str | None = None  # "sod" (down) / "sou" (up)
    # Original MIDI note-off time before the monophonic cut shortened `end`.
    raw_end: float = 0.0
    # Dettato sometimes splits a slide-out into source + faint tail note.
    tie_bleed: bool = False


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


def _drop_short_overlap_artifacts(notes: list[Note]) -> tuple[list[Note], int]:
    """Drop very short blips that overlap a much longer, louder note.

    Dettato occasionally emits a brief ghost/pitch-transition event a few
    milliseconds before the real picked note (often at a lower pitch), which
    overlaps the start of a 0.4-0.5s main note. The old "keep the lowest note
    for close onsets" merge then kept the 80ms ghost and discarded the
    sustained note, leaving a 32nd note followed by phantom rests. Only drop
    a short event when a clearly longer and louder note overlaps its onset;
    real chords and repeated notes keep the existing merge behaviour.
    """
    if not notes:
        return notes, 0
    kept: list[Note] = []
    dropped: list[Note] = []
    for i, note in enumerate(notes):
        short = note.end - note.start
        ghost = False
        if short <= 0.10:
            for peer in notes[i + 1:]:
                if peer.start - note.start > 0.045:
                    break
                long = peer.end - peer.start
                if (
                    peer.start < note.end
                    and long >= 0.15
                    and long >= 4.0 * short
                    and peer.velocity >= note.velocity + 15
                ):
                    ghost = True
                    break
            if not ghost:
                for peer in notes[max(0, i - 3):i]:
                    if note.start - peer.start > 0.045:
                        continue
                    long = peer.end - peer.start
                    if (
                        note.start < peer.end
                        and long >= 0.15
                        and long >= 4.0 * short
                        and peer.velocity >= note.velocity + 15
                    ):
                        ghost = True
                        break
        if ghost:
            dropped.append(note)
        else:
            kept.append(note)
    if dropped:
        sample = ", ".join(
            f"{midi_name(n.pitch)}@{n.start:.2f}s({n.end - n.start:.3f}s)"
            for n in dropped[:6]
        )
        print(
            f"dropped {len(dropped)} short overlapping artifact(s): {sample}",
            file=sys.stderr,
        )
    return kept, len(dropped)


def _absorb_same_pitch_tails(
    notes: list[Note],
    max_tail: float = 0.10,
) -> tuple[list[Note], int]:
    """Fold a very short same-pitch tail into the preceding sustained note.

    Dettato's note tracker sometimes re-triggers the same pitch for 70-90ms
    at the end of a long note without any silence or new pick (a duplicate
    note-on while the first note is still held). Those tails otherwise become
    32nd notes followed by phantom rests. Keep the earlier note and extend it
    through the tail; the long-note/tail ratio keeps genuine repeated short
    notes from being swallowed.
    """
    if not notes:
        return notes, 0
    kept: list[Note] = []
    absorbed = 0
    for note in notes:
        if kept:
            prev = kept[-1]
            prev_end = max(prev.raw_end, prev.end)
            tail = max(note.raw_end, note.end) - note.start
            prev_dur = prev_end - prev.start
            gap = note.start - prev_end
            if (
                note.pitch == prev.pitch
                and -0.01 <= gap <= 0.01
                and tail <= max_tail
                and prev_dur >= 0.25
                and prev_dur >= 3.0 * tail
            ):
                new_end = max(prev_end, note.raw_end, note.end)
                prev.raw_end = new_end
                prev.end = max(prev.end, new_end)
                absorbed += 1
                continue
        kept.append(note)
    if absorbed:
        reflow_notes(kept)
        print(
            f"absorbed {absorbed} short same-pitch tail(s) into preceding note",
            file=sys.stderr,
        )
    return kept, absorbed


def parse_notes(path: Path, track_filter: str | None) -> tuple[list[Note], float]:
    mid = mido.MidiFile(path)
    tempos = tempo_map(mid)

    tracks = select_tracks(mid.tracks, track_filter)
    names = [name or "(unnamed)" for name, _, _, _ in (_track_info(t) for t in tracks)]
    print(f"selected track(s): {', '.join(names)}", file=sys.stderr)

    notes: list[Note] = []
    for track in tracks:
        # Dettato can leave a one-tick overlap between consecutive notes of
        # the same pitch, so note_on for the next pluck arrives before the
        # previous note_off. A single active slot overwrites the earlier note
        # and the following note_off then truncates the new note to a few
        # milliseconds (dropped later as a micro note), leaving phantom rests.
        # Pair events FIFO per (channel, pitch) to keep both real notes.
        active: dict[tuple[int, int], deque[tuple[int, int]]] = defaultdict(deque)
        tick = 0
        for msg in track:
            tick += msg.time
            if msg.type == "note_on" and msg.velocity > 0:
                active[(msg.channel, msg.note)].append((tick, msg.velocity))
            elif msg.type in ("note_off", "note_on"):
                queue = active.get((msg.channel, msg.note))
                if queue:
                    start_tick, vel = queue.popleft()
                    notes.append(Note(
                        tick_to_seconds(start_tick, mid.ticks_per_beat, tempos),
                        tick_to_seconds(tick, mid.ticks_per_beat, tempos),
                        msg.note, vel,
                    ))
        for (_, pitch), queue in active.items():
            for start_tick, vel in queue:
                notes.append(Note(
                    tick_to_seconds(start_tick, mid.ticks_per_beat, tempos),
                    tick_to_seconds(tick, mid.ticks_per_beat, tempos),
                    pitch, vel,
                ))

    notes = [n for n in notes if n.end > n.start and 20 <= n.pitch <= 72]
    for n in notes:
        n.raw_end = n.end
    notes.sort(key=lambda n: (n.start, n.pitch))
    notes, _ = _drop_short_overlap_artifacts(notes)

    # Keep the lowest note when several notes start together (bass root).
    merged: list[Note] = []
    for n in notes:
        if merged and abs(n.start - merged[-1].start) < 0.03:
            if n.pitch < merged[-1].pitch:
                merged[-1] = n
        else:
            merged.append(n)

    # Force monophonic: a new note cuts the previous one. Before cutting,
    # remember how the performance articulated - a zero/negative gap means the
    # next onset arrived while the previous note was still sounding, which is
    # the evidence for legato playing (hammer-on, pull-off, slide, tie).
    prev: Note | None = None
    result: list[Note] = []
    for n in merged:
        if prev is not None:
            n.gap = n.start - prev.raw_end
            if prev.raw_end > n.start:
                prev.end = n.start
        result.append(n)
        prev = n
    result = [n for n in result if n.end > n.start]
    result, _ = _absorb_same_pitch_tails(result)

    return result, first_bpm(tempos)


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


def drop_suspicious_high_notes(
    notes: list[Note], tuning: list[int]
) -> tuple[list[Note], int]:
    """Drop high-register Dettato false positives (overtones / bleed).

    Bass transcription occasionally emits very high short blips while a lower
    note is still ringing (e.g. the 6th harmonic of an open string being read
    as G4). They are not out of the instrument range, so ``drop_out_of_range``
    keeps them and the fret DP turns them into implausible 18th-24th fret
    positions. A real high-register bass note is a deliberate, sustained and
    clearly picked event; a weak blip that overlaps the previous note, is
    shorter than a 16th-ish span, or is much softer than the song's attacks is
    an overtone artefact instead.
    """
    if not notes:
        return notes, 0
    high_start = tuning[-1] + 18  # fret 18+ on the highest string
    velocities = sorted(n.velocity for n in notes)
    median_velocity = velocities[len(velocities) // 2]
    kept: list[Note] = []
    dropped: list[Note] = []
    for note in notes:
        if note.pitch >= high_start:
            duration = note.end - note.start
            overlaps_prev = note.gap < -0.08
            short_blip = duration <= 0.18
            quiet_blip = note.velocity <= median_velocity - 10 and duration < 0.35
            if overlaps_prev or short_blip or quiet_blip:
                dropped.append(note)
                continue
        kept.append(note)
    if dropped:
        sample = ", ".join(
            f"{midi_name(n.pitch)}@{n.start:.1f}s" for n in dropped[:6]
        )
        print(
            f"dropped {len(dropped)} suspicious high-register note(s): "
            f"{sample}{'...' if len(dropped) > 6 else ''}",
            file=sys.stderr,
        )
    return kept, len(dropped)


def reflow_notes(notes: list[Note]) -> None:
    """Recompute monophonic end times and performance gaps after drops.

    ``parse_notes`` cuts every note at the next onset and records the raw gap
    before doing so. Dropping a false/bleed note later would otherwise leave
    the previous note shortened and its successor's ``gap``/``velocity`` pair
    measured against the wrong note, which can create fake rests or (worse)
    fake hammer-on/pull-off links. ``raw_end`` keeps the original MIDI
    note-off time so the chain can be rebuilt cleanly.
    """
    if not notes:
        return
    for note in notes:
        if note.raw_end <= note.start:
            note.raw_end = note.end
        note.end = note.raw_end
    for prev, note in zip(notes, notes[1:]):
        note.gap = note.start - prev.raw_end
        if prev.end > note.start:
            prev.end = note.start


def drop_bleed_notes(notes: list[Note]) -> tuple[list[Note], int]:
    """Drop quiet short notes Dettato hallucinates inside a ringing bass note.

    Polyphonic bleed/overtones show up as a short, much softer note whose raw
    onset lies well inside the previous note's true sustain (negative gap).
    Requiring overlap (not just a soft attack) is what separates this from a
    real hammer-on/pull-off or a deliberately quiet ghost note: those are
    either re-picked (positive gap) or still overlap with similar velocity.
    """
    if not notes:
        return notes, 0
    kept: list[Note] = []
    dropped: list[Note] = []
    for note in notes:
        if kept:
            prev = kept[-1]
            duration = note.end - note.start
            if (
                duration <= 0.30
                and note.gap <= -0.115
                and note.velocity <= 0.8 * prev.velocity
                and note.velocity <= 105
            ):
                dropped.append(note)
                continue
        kept.append(note)
    if dropped:
        sample = ", ".join(
            f"{midi_name(n.pitch)}@{n.start:.1f}s" for n in dropped[:8]
        )
        print(
            f"dropped {len(dropped)} overlapping bleed note(s): {sample}",
            file=sys.stderr,
        )
    return kept, len(dropped)


def drop_micro_notes(notes: list[Note], min_seconds: float = 0.015) -> tuple[list[Note], int]:
    """Drop near-zero-length Dettato glitches.

    The repairer occasionally emits a duplicate onset a few milliseconds wide
    (e.g. the same pitch immediately before a real note). It is far shorter
    than any playable 32nd note and only creates a spurious grace/rest in the
    score, so discard it before articulation detection.
    """
    if not notes:
        return notes, 0
    kept: list[Note] = []
    dropped_notes: list[Note] = []
    for note in notes:
        duration = max(note.end, note.raw_end) - note.start
        if duration >= min_seconds:
            kept.append(note)
        else:
            dropped_notes.append(note)
    dropped = len(dropped_notes)
    if dropped:
        sample = ", ".join(
            f"{midi_name(n.pitch)}@{n.start:.2f}s({max(n.end, n.raw_end)-n.start:.3f}s)"
            for n in dropped_notes[:8]
        )
        print(
            f"dropped {dropped} micro-duration note(s): {sample[:160]}",
            file=sys.stderr,
        )
    return kept, dropped


def _load_audio_mono(audio_path: Path):
    """Load an audio file as mono float32 samples (for audio-guided cleanup)."""
    import soundfile as sf

    data, sr = sf.read(str(audio_path), always_2d=True, dtype="float32")
    return data.mean(axis=1), int(sr)


def drop_silent_notes(
    notes: list[Note],
    audio_path: Path,
    absolute_rms: float = 0.0008,
    relative_rms: float = 0.02,
) -> tuple[list[Note], int]:
    """Drop Dettato notes that fall in effectively silent stem regions.

    On an isolated bass stem the intro before the bass enters can be near
    digital silence (-80 dBFS), yet Dettato still emits confident high-velocity
    notes from tiny guitar bleed or model noise. Those hallucinations used to
    survive as high-fret notes in the opening bars. A real bass attack is far
    louder than both the absolute floor and the song's typical note energy, so
    compare each note's onset RMS against the 75th percentile of all notes.
    """
    if not notes:
        return notes, 0
    try:
        import numpy as np

        samples, sr = _load_audio_mono(audio_path)
    except Exception as exc:  # noqa: BLE001 - audio hints are optional
        print(f"silence cleanup skipped: {exc}", file=sys.stderr)
        return notes, 0

    energies: list[float] = []
    for note in notes:
        start = max(0, int(round((note.start - 0.02) * sr)))
        end = min(len(samples), int(round((note.start + 0.15) * sr)))
        if end <= start:
            energies.append(0.0)
            continue
        segment = samples[start:end].astype(np.float32)
        energies.append(float(np.sqrt(np.mean(segment * segment))))

    reference = float(np.percentile(energies, 75))
    threshold = max(absolute_rms, reference * relative_rms)
    kept: list[Note] = []
    dropped: list[Note] = []
    for note, energy in zip(notes, energies):
        if energy < threshold:
            dropped.append(note)
        else:
            kept.append(note)

    if dropped:
        sample = ", ".join(
            f"{midi_name(n.pitch)}@{n.start:.2f}s" for n in dropped[:8]
        )
        print(
            f"dropped {len(dropped)} note(s) in near-silent stem regions: "
            f"{sample}{'...' if len(dropped) > 8 else ''}",
            file=sys.stderr,
        )
    return kept, len(dropped)


def _cleanup_pitch_bounds(
    tuning: list[int] | None, score_transpose: int
) -> tuple[int, int]:
    """MIDI range (original audio pitch) the audio cleanup/recovery may inspect."""
    if not tuning or len(tuning) <= 4:
        # Keep four-string output byte-for-byte identical to earlier releases.
        return 24, 60
    low = min(24, tuning[0] - score_transpose)
    high = max(60, tuning[-1] + 24)
    return low, high


def _fundamental_min_freq(tuning: list[int] | None, score_transpose: int) -> float:
    if not tuning or len(tuning) <= 4:
        return 35.0
    low, _ = _cleanup_pitch_bounds(tuning, score_transpose)
    # Slight margin so the lowest open string's spectral peak is inside the band.
    return min(35.0, 440.0 * 2.0 ** ((low - 69.0) / 12.0) * 0.97)


def _harmonic_pitch_scores(
    samples,
    sr: int,
    t0: float,
    t1: float,
    pitch_low: int = 24,
    pitch_high: int = 60,
):
    """Weighted harmonic scores for bass pitches over [t0, t1] seconds.

    Returns ``(pitches, scores, fundamental_peaks, rms)`` where ``pitches`` are
    original-audio MIDI numbers (without display transposition). Returns None
    when the window is too short to analyse.
    """
    import numpy as np

    a = max(0, int(round(t0 * sr)))
    b = min(len(samples), int(round(t1 * sr)))
    if b - a < max(256, int(0.04 * sr)):
        return None
    seg = samples[a:b].astype(np.float32)
    nfft = 65536
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)).astype(np.float32), n=nfft))
    pitches = np.arange(pitch_low, pitch_high + 1, dtype=np.float32)
    f0 = 440.0 * 2.0 ** ((pitches - 69.0) / 12.0)
    harmonics = np.arange(1, 9, dtype=np.float32)
    weights = np.array([1.0, 0.7, 0.5, 0.4, 0.3, 0.25, 0.2, 0.15], dtype=np.float32)
    bins = np.clip(
        np.rint(f0[:, None] * harmonics[None, :] * nfft / sr).astype(np.int32),
        0,
        spec.shape[0] - 1,
    )
    scores = np.einsum("ph,h->p", spec[bins], weights)
    b0 = bins[:, 0]
    fund = np.maximum.reduce([
        spec[np.clip(b0 - 1, 0, spec.shape[0] - 1)],
        spec[b0],
        spec[np.clip(b0 + 1, 0, spec.shape[0] - 1)],
    ])
    rms = float(np.sqrt(np.mean(seg * seg)))
    return pitches, scores, fund, rms


def audio_cleanup_notes(
    notes: list[Note],
    audio_path: Path,
    score_transpose: int = 0,
    tuning: list[int] | None = None,
) -> tuple[list[Note], dict[str, int]]:
    """Conservative audio-guided removal of overtone/bleed artifacts.

    Only two clear cases are touched, both backed by the isolated bass stem:
    * a quieter note that starts well inside the previous note's sustain, whose
      own pitch has almost no harmonic energy while the audio still matches the
      previous note's pitch (an overtone/bleed event), is dropped so the
      previous sustain is restored;
    * a sustained non-octave mismatch is not guessed here - pitch corrections
      are limited to octave-only mismatches with strong agreement between a
      long and a short analysis window.
    """
    if not notes:
        return notes, {"overtones": 0, "pitchFixed": 0}
    try:
        import numpy as np

        samples, sr = _load_audio_mono(audio_path)
    except Exception as exc:  # noqa: BLE001 - audio hints are optional
        print(f"audio cleanup skipped: {exc}", file=sys.stderr)
        return notes, {"overtones": 0, "pitchFixed": 0}

    def own_score(res, target: int):
        pitches, scores, fund, rms = res
        idx = np.where(np.abs(pitches - target) < 0.01)[0]
        if not len(idx):
            return 0.0, 0.0, -1
        i = int(idx[0])
        top_i = int(np.argmax(scores))
        return (
            float(scores[i] / max(float(scores[top_i]), 1e-9)),
            float(scores[top_i]),
            int(round(float(pitches[top_i]))),
        )

    pitch_low, pitch_high = _cleanup_pitch_bounds(tuning, score_transpose)

    # Estimate the typical body strength of analysed notes so absolute gates
    # adapt to different stem levels.
    body_peaks: list[float] = []
    for note in notes:
        target = note.pitch - score_transpose
        if not pitch_low <= target <= pitch_high:
            continue
        res = _harmonic_pitch_scores(
            samples,
            sr,
            note.start + 0.02,
            min(note.end, note.start + 0.22),
            pitch_low=pitch_low,
            pitch_high=pitch_high,
        )
        if res is not None:
            body_peaks.append(float(res[1].max()))
    median_peak = float(np.median(body_peaks)) if body_peaks else 0.0

    overtones = 0
    pitch_fixed = 0
    kept: list[Note] = []
    for note in notes:
        target = note.pitch - score_transpose
        if kept and pitch_low <= target <= pitch_high:
            prev = kept[-1]
            prev_target = prev.pitch - score_transpose
            if (
                note.gap < -0.10
                and note.velocity <= prev.velocity - 6
                and pitch_low <= prev_target <= pitch_high
            ):
                res = _harmonic_pitch_scores(
                    samples,
                    sr,
                    note.start + 0.015,
                    min(max(note.raw_end, note.start + 0.10), note.start + 0.18),
                    pitch_low=pitch_low,
                    pitch_high=pitch_high,
                )
                if res is not None:
                    own_ratio, _, best = own_score(res, target)
                    if own_ratio < 0.18 and best == prev_target:
                        overtones += 1
                        continue

        # Octave-only correction with strong long+short window agreement.
        if (
            max(note.end, note.raw_end) - note.start >= 0.14
            and pitch_low <= target <= pitch_high
        ):
            long_res = _harmonic_pitch_scores(
                samples,
                sr,
                note.start + 0.025,
                min(max(note.end, note.raw_end), note.start + 0.27),
                pitch_low=pitch_low,
                pitch_high=pitch_high,
            )
            short_res = _harmonic_pitch_scores(
                samples,
                sr,
                note.start + 0.015,
                min(max(note.end, note.raw_end), note.start + 0.15),
                pitch_low=pitch_low,
                pitch_high=pitch_high,
            )
            if long_res is not None and short_res is not None:
                lr, lpeak, lbest = own_score(long_res, target)
                sr_ratio, speak, sbest = own_score(short_res, target)
                if (
                    lr < 0.15
                    and sr_ratio < 0.20
                    and lbest == sbest
                    and abs(abs(lbest - target) - 12) <= 0
                    and lpeak >= max(40.0, 0.25 * median_peak)
                ):
                    new_pitch = lbest + score_transpose
                    note.pitch = new_pitch
                    pitch_fixed += 1
        kept.append(note)

    if overtones:
        reflow_notes(kept)
        print(f"audio cleanup: dropped {overtones} overtone note(s)", file=sys.stderr)
    if pitch_fixed:
        print(f"audio cleanup: corrected {pitch_fixed} octave pitch error(s)", file=sys.stderr)
    return kept, {"overtones": overtones, "pitchFixed": pitch_fixed}


def _estimate_fundamental_pitch(
    samples, sr: int, t0: float, t1: float, min_freq: float = 35.0
):
    """Estimate bass fundamental in a short window; returns (midi, float, peak)."""
    import numpy as np

    a = max(0, int(round(t0 * sr)))
    b = min(len(samples), int(round(t1 * sr)))
    if b - a < max(256, int(0.04 * sr)):
        return None
    seg = samples[a:b].astype(np.float32)
    nfft = 65536
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)).astype(np.float32), n=nfft))
    freqs = np.fft.rfftfreq(nfft, 1.0 / sr)
    lo = max(1, int(min_freq * nfft / sr))
    hi = min(len(spec) - 2, int(300.0 * nfft / sr))
    if hi <= lo:
        return None
    k = lo + int(np.argmax(spec[lo:hi]))
    f = float(freqs[k])
    peak = float(spec[k])
    # Bass fundamentals are sometimes weaker than the second harmonic; fold a
    # dominant harmonic down when the subharmonic peak is still substantial.
    for div, min_ratio in ((2.0, 0.25), (3.0, 0.40)):
        cand = f / div
        if cand < min_freq:
            continue
        idx = int(round(cand * nfft / sr))
        lo2 = max(1, idx - 2)
        hi2 = min(len(spec) - 1, idx + 3)
        k2 = lo2 + int(np.argmax(spec[lo2:hi2]))
        if spec[k2] / max(peak, 1e-9) >= min_ratio:
            k = k2
            f = float(freqs[k2])
            peak = float(spec[k2])
            break
    y0 = math.log(float(spec[k - 1]) + 1e-9)
    y1 = math.log(float(spec[k]) + 1e-9)
    y2 = math.log(float(spec[k + 1]) + 1e-9)
    denom = y0 - 2.0 * y1 + y2
    delta = 0.5 * (y0 - y2) / denom if abs(denom) > 1e-12 else 0.0
    f = (k + delta) * sr / nfft
    midi_val = 69.0 + 12.0 * math.log2(max(f, 1e-6) / 440.0)
    return int(round(midi_val)), float(midi_val), peak


def recover_audio_onsets(
    notes: list[Note],
    grid: "BeatGrid",
    audio_path: Path,
    score_transpose: int = 0,
    tuning: list[int] | None = None,
    max_fret: int = 24,
) -> tuple[list[Note], int]:
    """Recover clean missing bass attacks from the isolated stem.

    Very conservative: only 16th-grid slots without a MIDI onset or active
    sustain are considered, the stem must show a sharp attack (post/pre RMS
    ratio >= 2.0 and an audible post level), the pitch must be stable across
    the start/end halves of the window, and the fundamental peak must be
    clearly above the noise floor. The note lasts until the next existing or
    recovered onset.
    """
    if not notes:
        return notes, 0
    try:
        import numpy as np

        samples, sr = _load_audio_mono(audio_path)
    except Exception as exc:  # noqa: BLE001 - audio hints are optional
        print(f"audio onset recovery skipped: {exc}", file=sys.stderr)
        return notes, 0

    def grid_time(pos: float) -> float:
        times = grid.beat_times
        indices = grid.beat_indices
        if not times:
            return grid.anchor + pos * grid.period
        if pos <= indices[0]:
            return times[0] + (pos - indices[0]) * grid.period
        if pos >= indices[-1]:
            return times[-1] + (pos - indices[-1]) * grid.period
        i = bisect.bisect_right(indices, pos) - 1
        if indices[i] == pos:
            return times[i]
        span = indices[i + 1] - indices[i]
        if span <= 0:
            return times[i]
        return times[i] + (times[i + 1] - times[i]) * (pos - indices[i]) / span

    step = grid.snap_units / float(grid.units_per_beat)
    min_pos = math.floor(min(grid.position(n.start) for n in notes) / step) * step
    max_pos = max(grid.position(max(n.end, n.raw_end)) for n in notes) + step
    slot = min_pos
    candidates: list[dict] = []
    index = 0
    while slot <= max_pos + 1e-9:
        t = grid_time(slot)
        if all(abs(n.start - t) >= 0.09 for n in notes) and not any(
            n.start < t - 0.04 and max(n.end, n.raw_end) > t + 0.07 for n in notes
        ):
            pre = samples[max(0, int((t - 0.055) * sr)): int(t * sr)]
            a = int((t + 0.008) * sr)
            post = samples[a: a + int(0.05 * sr)]
            if len(pre) and len(post):
                rpre = float(np.sqrt(np.mean(pre * pre)))
                rpost = float(np.sqrt(np.mean(post * post)))
                ratio = rpost / max(rpre, 1e-4)
                if ratio >= 2.0 and rpost >= 0.022:
                    candidates.append({"pos": slot, "t": t})
        index += 1
        slot = min_pos + index * step

    if not candidates:
        return notes, 0

    events = [n.start for n in notes] + [c["t"] for c in candidates]
    low = tuning[0] if tuning else 24
    high = (tuning[-1] + max_fret) if tuning else 60
    pitch_low, pitch_high = _cleanup_pitch_bounds(tuning, score_transpose)
    min_freq = _fundamental_min_freq(tuning, score_transpose)
    recovered: list[Note] = []
    for c in candidates:
        t = c["t"]
        later = sorted(ev for ev in events if ev > t + 0.045)
        nxt = later[0] if later else t + 0.5
        span = max(0.06, nxt - t)
        offset = max(0.015, min(0.09, span - 0.13))
        length = min(0.20, max(0.07, span - offset - 0.008))
        # Whole-window estimate plus two half-window stability checks.
        est = _estimate_fundamental_pitch(
            samples, sr, t + offset, t + offset + length, min_freq=min_freq
        )
        h1 = _estimate_fundamental_pitch(
            samples, sr, t + offset, t + offset + length * 0.5, min_freq=min_freq
        )
        h2 = _estimate_fundamental_pitch(
            samples,
            sr,
            t + offset + length * 0.5,
            t + offset + length,
            min_freq=min_freq,
        )
        if est is None or h1 is None or h2 is None:
            continue
        midi, midi_f, peak = est
        if peak < 30.0 or abs(h1[1] - h2[1]) > 1.0:
            continue
        note_pitch = midi + score_transpose
        if not low <= note_pitch <= high or not pitch_low <= midi <= pitch_high:
            continue
        end = min(nxt, t + 2.0)
        if end <= t + 0.04:
            continue
        recovered.append(Note(t, end, note_pitch, 120))
        events.append(t)

    if not recovered:
        return notes, 0
    for n in recovered:
        n.raw_end = n.end
    merged = sorted(notes + recovered, key=lambda n: (n.start, n.pitch))
    reflow_notes(merged)
    print(f"audio onset recovery: inserted {len(recovered)} note(s)", file=sys.stderr)
    return merged, len(recovered)


def assign_fret(
    notes: list[Note],
    tuning: list[int],
    max_fret: int = 24,
    pair_bonus: dict[int, float] | None = None,
    avoid_open: set[int] | None = None,
) -> list[tuple[int, int]]:
    """DP: choose (string, fret) with a playable four-fret hand window.

    A fingering state is (string, fret, hand_anchor), where ``hand_anchor`` is
    the fret under the index finger and the hand covers
    ``anchor..anchor+3``. Keeping a phrase in one position avoids chasing the
    numerically lowest fret for every note (the old linear-fret DP put almost
    everything in first position and over-used open strings). Open strings do
    not constrain the fretting hand and start with anchor 0 before the first
    fretted note. Repeated pitches keep their fingering unless the phrase
    movement justifies a change, and string skips get progressively more
    expensive with distance.

    ``pair_bonus[i]`` rewards putting notes[i-1] and notes[i] on the same
    string (negative cost). It is used on a second pass to make likely
    hammer-on/pull-off and slide pairs actually playable as such.
    ``avoid_open`` penalises open-string candidates for notes that need a
    fretted position to slide into or out of.
    """
    if not notes:
        return []

    # Candidates per note: (string, fret, string_index)
    candidates: list[list[tuple[int, int, int]]] = []
    for n in notes:
        opts: list[tuple[int, int, int]] = []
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

    def static_cost(fret: int, anchor: int) -> float:
        if fret == 0:
            # Open strings are convenient but not free: a small penalty keeps
            # them from pulling notes out of an established higher position.
            return 0.25
        # Fingers stretch away from the index-finger anchor; a note at the
        # index fret is cheapest, pinky position costs a little more.
        return 0.035 * (fret - anchor)

    def string_jump_cost(delta: int) -> float:
        # Adjacent string crossing is cheap; skipping strings gets steeply
        # more expensive with each skipped string.
        return 0.10 * delta + 0.22 * (delta * (delta - 1)) / 2.0

    # States are (string, fret, string_idx, anchor). Anchor 0 means the hand
    # has not been positioned yet (leading open strings only).
    states_per_note: list[list[tuple[int, int, int, int]]] = []
    dp: list[list[tuple[float, int]]] = []
    for i, opts in enumerate(candidates):
        note_states: list[tuple[int, int, int, int]] = []
        for string, fret, idx in opts:
            if fret == 0:
                if i == 0:
                    anchors = [0]
                else:
                    # An open string leaves the fretting hand free, so either
                    # neighbouring phrase may pick its own position.
                    anchors = list(range(1, max_fret + 1))
            else:
                anchors = list(range(max(1, fret - 3), fret + 1))
            for anchor in anchors:
                note_states.append((string, fret, idx, anchor))

        row: list[tuple[float, int]] = []
        avoid = bool(avoid_open and i in avoid_open)
        for string, fret, idx, anchor in note_states:
            base = static_cost(fret, anchor)
            if avoid and fret == 0:
                base += 2.5
            if i == 0:
                row.append((base, -1))
                continue
            same_pitch = notes[i].pitch == notes[i - 1].pitch
            best_cost = math.inf
            best_prev = 0
            bonus = pair_bonus.get(i, 0.0) if pair_bonus else 0.0
            for pi, (pstring, pfret, pidx, panchor) in enumerate(
                states_per_note[i - 1]
            ):
                cost = dp[i - 1][pi][0] + base
                # Hand-position travel: small shifts are plausible, larger
                # leaps are progressively discouraged. Open strings on either
                # side free the fretting hand, so they do not constrain it.
                if pfret > 0 and fret > 0 and anchor != panchor:
                    shift = abs(anchor - panchor)
                    cost += 0.35 * shift
                    if shift >= 4:
                        cost += 0.35 + 0.10 * (shift - 4)
                if same_pitch:
                    # Repeat the same string/fret unless voice-leading clearly
                    # wants a different position.
                    if string == pstring and fret == pfret:
                        cost -= 1.2
                    else:
                        cost += 1.0
                if string != pstring:
                    delta = abs(string - pstring)
                    cost += string_jump_cost(delta)
                    if delta >= 2 and abs(fret - pfret) > 4:
                        cost += 0.25
                elif bonus:
                    # A legato/slide pair that stays on one string can be
                    # played as written.
                    cost += bonus
                if cost < best_cost:
                    best_cost, best_prev = cost, pi
            row.append((best_cost, best_prev))
        states_per_note.append(note_states)
        dp.append(row)

    # Backtrack.
    choice = min(range(len(states_per_note[-1])), key=lambda c: dp[-1][c][0])
    result: list[tuple[int, int]] = []
    for i in range(len(notes) - 1, -1, -1):
        string, fret, _, _ = states_per_note[i][choice]
        result.append((string, fret))
        choice = dp[i][choice][1]
    result.reverse()
    return result


# Score time is tracked in ticks where a quarter note is UNITS_PER_QUARTER
# ticks. 24 is divisible by 8 (binary 32nd notes are 3 ticks) and by 3, so the
# same integer timeline expresses both straight 16th/32nd subdivisions and
# eighth-note triplets/swing (a triplet eighth is 8 ticks). Ornaments can keep
# 32nd (3 ticks) or triplet-16th (4 ticks) resolution instead of being flattened.
UNITS_PER_QUARTER = 24
UNITS_PER_32ND = 3
# Normal quantization steps per feel: straight 16th (6 ticks) and triplet
# eighth (8 ticks). Explicit ornaments keep the finer step next to them.
BINARY_SNAP = 6
BINARY_FINE = 3
TERNARY_SNAP = 8
TERNARY_FINE = 4


def bar_units_for(time_signature: tuple[int, int]) -> int:
    """Bar length in ticks for a supported time signature (0 if invalid)."""
    beats, unit = time_signature
    if beats <= 0 or unit <= 0 or (beats * 96) % unit != 0:
        return 0
    return int(beats * 96 // unit)

# Articulation heuristics. All deliberately conservative: an ambiguous case
# stays a plain note rather than a wrong symbol.
REATTACK_GAP = 0.045      # s of silence between two notes = a fresh pick
OVERLAP_GAP = -0.02       # next onset this much before the prev end = legato
VELOCITY_DROP = 8         # hammer/pull target is picked softer than its origin
ORNAMENT_MAX = 0.18       # beats: shorter than a 16th (~0.25 beat)
ORNAMENT_MAIN = 0.40      # beats: the note after an ornament is at least this
ORNAMENT_LEAP = 5         # semitones: max leap for slide-in ornaments
SLIDE_LEAP = 4            # semitones: max leap for a two-note shift slide
SLIDE_OFF_GRID = 0.04     # beats: slide arrival must sit this far off the 32nd grid
HAMMER_LEAP = 5           # semitones: max hammer-on / pull-off distance
GHOST_RATIO = 0.55        # velocity this fraction below the median = ghost note
DEAD_RATIO = 0.45         # even quieter + short = dead (muted) note


# Note values in ticks (quarter = 24). Dotted values are emitted as a single
# alphaTex beat with the `{d}` beat effect (e.g. 1.5 beats -> "4{d}") instead
# of a tied quarter+eighth. Triplet values carry `{tu 3}`: 8 ticks is a triplet
# eighth, 16 a triplet quarter, 4/2 the finer triplet subdivisions. They are
# listed after the straight values of the same size so a plain value always
# wins when both fit; tuplets only appear for lengths straight notes cannot
# express (e.g. 8, 16, 20=16+4, 32=24+8).
_DURATION_VALUES: list[tuple[int, str, int, bool]] = [
    (96, "1", 0, False),
    (72, "2", 1, False),
    (48, "2", 0, False),
    (36, "4", 1, False),
    (24, "4", 0, False),
    (18, "8", 1, False),
    (16, "4", 0, True),
    (12, "8", 0, False),
    (9, "16", 1, False),
    (8, "8", 0, True),
    (6, "16", 0, False),
    (4, "16", 0, True),
    (3, "32", 0, False),
    (2, "32", 0, True),
]


def split_durations(n32: int) -> list[tuple[int, str, int, bool]]:
    """Decompose a length in ticks into plain/dotted/triplet note values.

    Greedy largest-first yields a single dotted value for all common straight
    lengths (3 beats, 1.5 beats, 0.75 beat, 0.375 beat), a triplet value for
    triplet lengths, and falls back to tied values for unusual remainders.
    Every reachable length is an exact sum of the returned chunks.
    """
    out: list[tuple[int, str, int, bool]] = []
    remaining = int(n32)
    while remaining > 0:
        for units, token, dots, tuplet in _DURATION_VALUES:
            if units > remaining:
                continue
            # Do not spend an odd value on an even remainder: everything left
            # would be odd and cannot be assembled from the remaining values.
            if remaining % 2 == 0 and units % 2 == 1:
                continue
            out.append((units, token, dots, tuplet))
            remaining -= units
            break
        else:
            break
    return out


def _beat_effect(dots: int, tuplet: bool) -> str:
    names: list[str] = []
    if dots == 1:
        names.append("d")
    elif dots == 2:
        names.append("dd")
    if tuplet:
        names.append("tu 3")
    return "{" + " ".join(names) + "}" if names else ""


def _round_u(value: float) -> int:
    """Round to whole 32nd units, half up (stable, not banker's rounding)."""
    return math.floor(value + 0.5)


def emit_note(row: dict, n32: int, crosses_bar: bool) -> list[str]:
    """Emit one quantized note, using dotted values where exact.

    alphaTex note effects sit between the string number and the duration
    ("3.4{h}.8"), while beat effects such as the dot marker follow the
    duration ("3.4.4{d}"). Verified against alphaTab's parser/exporter.

    Hammer/slide origins live on the chunk that sits right in front of the
    destination note: for plain rows that is the (only) chunk, for split rows
    the final tie continuation. Slide-in marks sit on the note's attack;
    slide-out marks sit on the last chunk and are emitted even when the note
    is carried across a bar as a tie."""
    chunks = split_durations(n32)
    if not chunks:
        return []
    flag = row.get("flag")
    flag_chunk = 0
    if flag in ("h", "sl"):
        if crosses_bar or row.get("tied"):
            # alphaTab links {h}/{sl} to the next note on the same string; a
            # tie continuation or bar-crossing in between would steal the link.
            flag = None
        elif len(chunks) > 1:
            flag_chunk = len(chunks) - 1  # mark the last chunk instead
    slide_in = row.get("slide_in")
    slide_out = row.get("slide_out")

    def note_effects(chunk_idx: int) -> str:
        names: list[str] = []
        if flag and chunk_idx == flag_chunk:
            names.append(flag)
        if slide_in and chunk_idx == 0 and not row.get("tied"):
            names.append(slide_in)
        if slide_out and chunk_idx == 0 and not crosses_bar:
            names.append(slide_out)
        return "{" + " ".join(names) + "}" if names else ""

    fret, string = row["fret"], row["string"]
    parts = []
    for idx, (_, duration, dots, tuplet) in enumerate(chunks):
        if idx == 0 and not row.get("tied"):
            token = f"{fret}.{string}"
            token += note_effects(idx)
            token += f".{duration}"
            token += _beat_effect(dots, tuplet)
            parts.append(token)
        else:
            # alphaTex ties: "-.<string>.<duration>" (the fret is implied by
            # the previous note on the same string). "-.<fret>.<string>..."
            # is parsed as an articulation and fails.
            token = f"-.{string}"
            token += note_effects(idx)
            token += f".{duration}"
            token += _beat_effect(dots, tuplet)
            parts.append(token)
    return parts


def emit_grace(row: dict) -> str:
    """A grace beat: takes no score time, glued in front of its main note."""
    token = f"{row['fret']}.{row['string']}"
    if row.get("flag") == "sl":
        token += "{sl}"
    return token + ".32{gr}"


def emit_rest(n32: int) -> list[str]:
    out: list[str] = []
    for _, token, dots, tuplet in split_durations(n32):
        out.append(f"r.{token}" + _beat_effect(dots, tuplet))
    return out


def articulation_candidates(
    notes: list[Note], slide_in_hints: dict[int, str] | None = None
) -> dict[int, float]:
    """Timing-only legato candidates, used on a second fingering pass to
    steer probable hammer/pull and slide pairs onto the same string.

    ``slide_in_hints`` can add a same-string bonus for an audio-confirmed
    slide target even when the previous note is in an earlier bar or separated
    by a short gap (e.g. the 3 -> 7 slide across bar 7/8)."""
    bonus: dict[int, float] = {}
    for i in range(1, len(notes)):
        a, b = notes[i - 1], notes[i]
        interval = b.pitch - a.pitch
        if b.start - a.end <= REATTACK_GAP:
            if interval == 0:
                bonus[i] = -1.4  # a tie merge needs one string
            elif abs(interval) <= HAMMER_LEAP:
                bonus[i] = -1.2  # hammer/pull or slide pair
        hint = slide_in_hints.get(i) if slide_in_hints else None
        same_direction = (
            (hint == "sib" and 0 < interval <= SLIDE_LEAP)
            or (hint == "sia" and -SLIDE_LEAP <= interval < 0)
        )
        if same_direction:
            bonus[i] = min(bonus.get(i, 0.0), -1.8)
    return bonus


def _percentile(values: list[int], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * q / 100.0
    low, high = math.floor(k), math.ceil(k)
    if low == high:
        return float(ordered[int(k)])
    return ordered[low] * (high - k) + ordered[high] * (k - low)


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        return 0.0
    mid = n // 2
    return ordered[mid] if n % 2 else (ordered[mid - 1] + ordered[mid]) / 2.0


def _harmonic_contours(
    samples,
    sr: int,
    notes: list[Note],
    score_transpose: int = 0,
) -> list[list[tuple[float, float, float]]]:
    """Pitch contour of every note from the isolated bass stem.

    Each frame is a 45 ms Hann window evaluated on a 0.1-semitone grid within
    +/-9 semitones of the MIDI note. The score is a weighted sum of the first
    six harmonics. Compared with raw autocorrelation, harmonic summation is
    much less prone to octave errors and momentary lag glitches on decaying
    bass notes. Returns ``(t_seconds_relative_to_note_start, pitch_offset_in_
    semitones, rms)`` tuples for each note (empty when the note is out of
    range).
    """
    import numpy as np

    samples = np.asarray(samples, dtype=np.float32)
    total = len(samples) / float(sr)
    window = 0.045
    n_win = max(256, int(round(window * sr)))
    nfft = 32768
    grid = np.arange(-9.0, 9.0001, 0.1, dtype=np.float32)
    weights = np.array([1.0, 0.8, 0.6, 0.5, 0.45, 0.4], dtype=np.float32)
    harmonics = np.arange(1, 7, dtype=np.float32)
    hann = np.hanning(n_win).astype(np.float32)
    contours: list[list[tuple[float, float, float]]] = []

    for idx, note in enumerate(notes):
        duration = note.end - note.start
        if duration < 0.10 or note.start < 0.0 or note.start >= total:
            contours.append([])
            continue
        next_start = notes[idx + 1].start if idx + 1 < len(notes) else total
        ns = next_start - note.start
        # Enough history for the slide-in onset check and the slide-out tail,
        # without running far into the next note.
        horizon = min(
            max(duration + 0.38, 0.30),
            ns + 0.26,
            total - note.start,
        )
        if horizon < 0.02:
            contours.append([])
            continue
        times: list[float] = []
        t = -0.08
        while t <= horizon + 1e-6:
            times.append(round(t, 4))
            t += 0.025
        centers = [note.start + t for t in times]
        starts = [int(round(c * sr)) - n_win // 2 for c in centers]
        frames = np.zeros((len(times), n_win), dtype=np.float32)
        for row, s in enumerate(starts):
            lo = max(0, s)
            hi = min(len(samples), s + n_win)
            if hi > lo:
                frames[row, lo - s:hi - s] = samples[lo:hi]
        rms = np.sqrt(np.mean(frames * frames, axis=1))
        if not np.any(rms > 1e-4):
            contours.append([])
            continue
        spec = np.abs(np.fft.rfft(frames * hann, n=nfft, axis=1))
        target = float(note.pitch - score_transpose)
        f0 = 440.0 * 2.0 ** ((target + grid - 69.0) / 12.0)
        harm_freqs = f0[:, None] * harmonics[None, :]
        bins = np.rint(harm_freqs * float(nfft) / float(sr)).astype(np.int32)
        np.clip(bins, 0, spec.shape[1] - 1, out=bins)
        scores = np.einsum("fgh,h->fg", spec[:, bins], weights)
        offsets = grid[np.argmax(scores, axis=1)]
        contours.append([
            (float(t), float(off), float(r))
            for t, off, r in zip(times, offsets, rms)
        ])
    return contours


def detect_audio_slides(
    notes: list[Note],
    audio_path: Path,
    score_transpose: int = 0,
) -> tuple[dict[int, str], dict[int, str]]:
    """Detect slide-in and slide-out articulations from the bass stem contour.

    MIDI note events alone cannot express a slide into a note (the pitch may
    glide during a rest/gap between bars) or a no-destination slide-out at the
    tail. The isolated bass audio can: around a slide-in target the early
    frames are offset from the target pitch and converge on it afterwards;
    around a slide-out the stable body pitch bends away in the tail.

    Returns two index maps keyed by position in ``notes``:
      * slide-in targets -> "sib" (glide up from below) / "sia" (down from above)
      * slide-out sources -> "sod" (down) / "sou" (up)
    """
    import soundfile as sf

    data, sr = sf.read(str(audio_path), always_2d=True, dtype="float32")
    samples = data.mean(axis=1)
    total = len(samples) / float(sr)
    contours = _harmonic_contours(samples, sr, notes, score_transpose)
    slide_in: dict[int, str] = {}
    slide_out: dict[int, str] = {}

    # --- slide-in: early frames approach the target after the attack starts.
    for idx, note in enumerate(notes):
        frames = contours[idx]
        if not frames:
            continue
        duration = note.end - note.start
        if duration < 0.12 or note.start < 0.0 or note.start >= total:
            continue
        next_start = notes[idx + 1].start if idx + 1 < len(notes) else total
        ns = next_start - note.start
        lim = min(0.30, ns + 0.02)
        f = [(t, p, r) for t, p, r in frames if -0.065 <= t <= lim]
        if len(f) < 5:
            continue
        max_rms = max((r for t, p, r in f if t <= 0.12), default=0.0)
        if max_rms < 0.055:
            continue
        f = [(t, p, r) for t, p, r in f if r >= 0.18 * max_rms]
        settled_pitch = [
            p for t, p, r in f if 0.12 <= t <= lim and abs(p) <= 0.45
        ]
        if len(settled_pitch) < 2 or abs(_median(settled_pitch)) > 0.35:
            continue
        early = [
            (t, p) for t, p, r in f
            if -0.05 <= t <= 0.11 and abs(p) <= 5.5
        ]
        if len(early) < 3:
            continue
        for sign, kind in ((-1.0, "sib"), (1.0, "sia")):
            pts = [
                (t, p) for t, p in early
                if 0.0 <= t <= 0.095 and sign * p >= 0.65 and abs(p) <= 4.2
            ]
            if len(pts) < 2:
                continue
            t_first = pts[0][0]
            seg = [
                (t, p) for t, p in early
                if t_first - 0.035 <= t <= 0.12
            ]
            max_step = max(
                (abs(b[1] - a[1]) for a, b in zip(seg, seg[1:])), default=0.0
            )
            opposite = sum(1 for t, p in seg if sign * p <= -0.6)
            if max_step > 2.35 or opposite:
                continue
            last_offset_t = max(t for t, p in pts if sign * p >= 0.65)
            if last_offset_t >= 0.035:
                slide_in[idx] = kind
                break

    # --- slide-out: stable body then a sustained, gradual tail bend.
    # Long release bends/next-note smears are rejected by requiring a stable
    # body, slow monotonic travel, intermediate pitch levels, sustained level
    # and no tail that merely settles on the next MIDI note's pitch.
    for idx, note in enumerate(notes):
        frames = contours[idx]
        if not frames:
            continue
        duration = note.end - note.start
        if duration < 0.20 or note.start < 0.0 or note.start >= total:
            continue
        nxt = notes[idx + 1] if idx + 1 < len(notes) else None
        next_start = nxt.start if nxt is not None else total
        ns = next_start - note.start
        next_offset = (nxt.pitch - note.pitch) if nxt is not None else 0.0
        next_velocity = nxt.velocity if nxt is not None else 0
        max_rms = max(
            (
                r for t, p, r in frames
                if 0.0 <= t <= min(duration, 0.5) + 0.02
            ),
            default=0.0,
        )
        if max_rms <= 1e-4:
            continue
        body: list[tuple[float, float, float]] = []
        for t, p, r in frames:
            if t < -0.005:
                continue
            if t > min(duration, 0.7) + 0.03:
                break
            if abs(p) <= 0.45 and r >= 0.20 * max_rms:
                body.append((t, p, r))
            elif body and (abs(p) > 0.45 or t - body[-1][0] > 0.06):
                break
        if len(body) < 3:
            continue
        body_end = body[-1][0]
        if body_end > duration + 0.02:
            continue
        body_rms = _median([r for t, p, r in body])
        if body_rms <= 1e-4:
            continue

        def try_direction(sign: float) -> bool:
            seq: list[tuple[float, float, float]] = []
            started = False
            for t, p, r in frames:
                if t <= body_end + 1e-6:
                    continue
                if t > min(duration + 0.38, ns + 0.26):
                    break
                v = sign * p
                if not started:
                    if 0.45 <= v <= 6.5 and r >= 0.05 * body_rms:
                        if t > duration + 0.05:
                            return False
                        started = True
                        seq = [(t, p, r)]
                    continue
                if v >= 8.5 or v <= 0.05:
                    break
                if t - seq[-1][0] > 0.075:
                    break
                if r < 0.045 * body_rms:
                    break
                prev_v = sign * seq[-1][1]
                if v < prev_v - 0.35:
                    break
                if v > prev_v + 2.65:
                    break
                seq.append((t, p, r))
            if len(seq) < 3:
                return False
            vals = [p for t, p, r in seq]
            times = [t for t, p, r in seq]
            rms_seq = [r for t, p, r in seq]
            ext = max(sign * p for p in vals)
            span = times[-1] - times[0]
            if ext < 2.75 or span < 0.11:
                return False
            vseq = [sign * p for p in vals]
            strong = sum(
                1 for a, b in zip(vseq, vseq[1:]) if b - a >= 0.25
            )
            if strong < 3 or times[0] < 0.60 * duration:
                return False
            if _median(rms_seq) / body_rms < 0.08:
                return False
            # Reject tails that simply settle on the next note's pitch.
            target_v = sign * next_offset
            plateau = 0
            for v in reversed(vseq):
                if abs(v - target_v) <= 0.75:
                    plateau += 1
                else:
                    break
            quiet_next = next_velocity <= 0.78 * max(note.velocity, 1)
            if plateau >= 3 and not (
                quiet_next and len(seq) >= 8 and span >= 0.15
            ):
                return False
            # Reject flat next-note transitions/stalls.
            max_flat = 0
            flat_run = 0
            for a, b in zip(vseq, vseq[1:]):
                if abs(b - a) < 0.25:
                    flat_run += 1
                    max_flat = max(max_flat, flat_run)
                else:
                    flat_run = 0
            if max_flat >= 3:
                return False
            # A loud next note would mask the tail; the bend must not linger.
            if (
                nxt is not None
                and next_velocity > 0.78 * max(note.velocity, 1)
                and times[-1] > ns + 0.13
            ):
                return False
            # Ringing slides decay; rising resonance or late attack bleed does not.
            if rms_seq[-1] > 1.15 * rms_seq[0]:
                return False
            if rms_seq[-1] > 2.0 * min(rms_seq):
                return False
            return True

        if try_direction(-1.0):
            slide_out[idx] = "sod"
        elif try_direction(1.0):
            slide_out[idx] = "sou"

    # A quiet sustain note under a slide-out's descending tail can itself look
    # like a slide-in target; it is part of the previous slide, not a new note.
    for idx in list(slide_in):
        if idx - 1 in slide_out:
            del slide_in[idx]

    return slide_in, slide_out


def detect_articulations(
    pairs: list[tuple[Note, tuple[int, int]]],
    grid: "BeatGrid",
    slide_in_hints: dict[int, str] | None = None,
    slide_out_hints: dict[int, str] | None = None,
) -> tuple[list[tuple[Note, tuple[int, int]]], dict[str, int]]:
    """Mark tie merges, grace notes, slides and hammer-on/pull-off origins.

    ``pairs`` are (note, (string, fret)) with aligned indices. Absorbed notes
    stay in the list but are skipped by the quantizer/emitter. Every rule is
    conservative: anything ambiguous stays a plain note.
    """
    counts: dict[str, int] = {
        "grace": 0, "slide": 0, "slideIn": 0, "slideOut": 0, "hammer": 0,
        "absorbed": 0, "ghost": 0, "dead": 0, "accent": 0,
    }

    def beats(note: Note) -> float:
        # Quarter-note beats, independent of which note value Beat This! used
        # as its tactus (e.g. dotted quarters in 6/8), so the articulation
        # thresholds keep the same musical meaning in every meter.
        return (
            (grid.position(note.end) - grid.position(note.start))
            * grid.units_per_beat
            / float(UNITS_PER_QUARTER)
        )

    # 1. Short-note runs in front of a long note: ornaments, and the pitch
    # glide of a real slide (the transcriber splits one slide into several
    # short neighbouring pitches).
    # NOTE: same-pitch contiguous pairs are NOT merged into ties. A bass
    # string keeps ringing between two plucks, so repeated notes come out
    # with a zero gap and a fresh onset - that is a re-pick, not a sustain.
    i = 0
    while i < len(pairs):
        run_end = i
        while (
            run_end + 1 < len(pairs)
            and beats(pairs[run_end][0]) <= ORNAMENT_MAX
            and beats(pairs[run_end + 1][0]) <= ORNAMENT_MAX
            and pairs[run_end + 1][0].start - pairs[run_end][0].end <= REATTACK_GAP
        ):
            run_end += 1
        run = pairs[i:run_end + 1]
        nxt = pairs[run_end + 1] if run_end + 1 < len(pairs) else None
        if (
            nxt is not None
            and len(run) >= 2
            and beats(nxt[0]) >= ORNAMENT_MAIN
            and nxt[0].start - run[-1][0].end <= REATTACK_GAP
        ):
            pitches = [pair[0].pitch for pair in run] + [nxt[0].pitch]
            steps = [b - a for a, b in zip(pitches, pitches[1:])]
            if (
                all(step != 0 and abs(step) <= ORNAMENT_LEAP for step in steps)
                and all((step > 0) == (steps[0] > 0) for step in steps)
                and abs(pitches[-1] - pitches[0]) <= 7
            ):
                # One glide: keep the first pitch as a grace slide into the
                # main note and drop the intermediate pitches.
                first = run[0][0]
                first.grace = True
                if abs(nxt[0].pitch - first.pitch) <= ORNAMENT_LEAP:
                    first.slide = True
                    counts["slide"] += 1
                for pair in run[1:]:
                    pair[0].absorbed = True
                counts["grace"] += 1
                counts["absorbed"] += len(run) - 1
                i = run_end + 1
                continue
        a = run[0]
        b = pairs[i + 1] if i + 1 < len(pairs) else None
        if (
            b is not None
            and not a[0].absorbed
            and beats(a[0]) <= ORNAMENT_MAX
            and beats(b[0]) >= ORNAMENT_MAIN
            and b[0].start - a[0].end <= REATTACK_GAP
        ):
            interval = b[0].pitch - a[0].pitch
            # A same-pitch short blip is normally a Dettato re-attack/decay
            # glitch, not a notated grace note; a grace note with a pitch
            # change remains useful (slide-in/ornament).
            if interval != 0 and a[1][0] == b[1][0] and abs(interval) <= ORNAMENT_LEAP:
                a[0].grace = True
                a[0].slide = True
                counts["grace"] += 1
                counts["slide"] += 1
            elif interval == 0:
                # Absorb duplicate short blips glued to the same-pitch main
                # note instead of emitting a spurious grace/extra attack.
                a[0].absorbed = True
                counts["absorbed"] += 1
        i += 1

    # 3. Two substantial notes, contiguous, small leap, and the target onset
    # lands between grid points: a picked slide into the next note.
    hinted = set(slide_in_hints or ()) | set(slide_out_hints or ())
    for idx in range(len(pairs) - 1):
        a_note, a_fret = pairs[idx]
        b_note, b_fret = pairs[idx + 1]
        if (
            a_note.grace or a_note.slide or a_note.hammer
            or a_note.absorbed or b_note.absorbed
            or idx in hinted or idx + 1 in hinted
        ):
            continue
        interval = b_note.pitch - a_note.pitch
        if not 1 <= abs(interval) <= SLIDE_LEAP or a_fret[0] != b_fret[0]:
            continue
        if b_note.start - a_note.end > REATTACK_GAP:
            continue
        if beats(a_note) < ORNAMENT_MAX or beats(b_note) < ORNAMENT_MAIN:
            continue
        units = grid.position(b_note.start) * grid.units_per_beat
        fine = getattr(grid, "fine_units", BINARY_FINE)
        off = abs(units - round(units / fine) * fine) / float(UNITS_PER_QUARTER)
        if off <= SLIDE_OFF_GRID:
            # An arrival on the grid is a normal pluck; leave it alone.
            continue
        a_note.slide = True
        a_note.end = b_note.start  # the slide fills the gap
        counts["slide"] += 1

    # 4. Hammer-on / pull-off: same string, small leap, and evidence that the
    # second note was not re-picked (it overlaps the previous note, or its
    # attack is clearly softer). The raw gap recorded at parse time is used:
    # by then the monophonic cut has already truncated note ends.
    for idx in range(len(pairs) - 1):
        a_note, a_fret = pairs[idx]
        b_note, b_fret = pairs[idx + 1]
        if (
            a_note.grace or a_note.slide or a_note.hammer
            or a_note.absorbed or b_note.absorbed
            or idx in hinted or idx + 1 in hinted
        ):
            continue
        interval = b_note.pitch - a_note.pitch
        if not 1 <= abs(interval) <= HAMMER_LEAP or a_fret[0] != b_fret[0]:
            continue
        if b_note.gap > REATTACK_GAP:
            continue
        if not (
            b_note.gap < OVERLAP_GAP
            or b_note.velocity <= a_note.velocity - VELOCITY_DROP
        ):
            continue
        a_note.hammer = True
        a_note.end = b_note.start
        counts["hammer"] += 1

    # 5. Audio-confirmed directional slides. Unlike {h}/{sl}, a slide-in marks
    # the destination note and a slide-out marks the source note itself, so
    # these do not need a next-note link and work across bars or gaps.
    if slide_in_hints or slide_out_hints:
        for idx, (note, (_, fret)) in enumerate(pairs):
            if note.absorbed or note.grace or note.hammer:
                # Keep ornaments and existing {h} origins unambiguous.
                continue
            in_hint = slide_in_hints.get(idx) if slide_in_hints else None
            if in_hint and fret > 0:
                if note.slide:
                    # The audio contour is stronger evidence than the
                    # grid-offset {sl} heuristic; prefer the directional mark.
                    note.slide = False
                    counts["slide"] -= 1
                note.slide_in = in_hint
                counts["slideIn"] += 1
                counts["slide"] += 1
                continue
            out_hint = slide_out_hints.get(idx) if slide_out_hints else None
            if out_hint and fret > 0:
                if note.slide:
                    note.slide = False
                    counts["slide"] -= 1
                note.slide_out = out_hint
                counts["slideOut"] += 1
                counts["slide"] += 1

    return pairs, counts


FEEL_TERNARY_RATIO = 0.55   # ternary grid must fit clearly better than binary
FEEL_MIN_NOTES = 24


def detect_rhythm_feel(
    notes: list[Note],
    grid: "BeatGrid",
    time_signature: tuple[int, int] = DEFAULT_TIME_SIGNATURE,
) -> tuple[str, dict[str, float]]:
    """Choose between the straight 16th grid and the triplet/swing grid.

    Both grids agree on every beat and on the half-beat, so only the offbeat
    onsets tell them apart: a swung/triplet song lands on 1/3 and 2/3 of the
    beat, a straight song on 1/4 and 3/4. The mean squared distance of every
    onset to each grid is compared; the ternary grid is chosen only when it
    fits clearly better (ratio <= FEEL_TERNARY_RATIO), so straight songs and
    ambiguous/loose transcriptions stay on the existing 16th grid.
    """
    info = {"binaryMse": 0.0, "ternaryMse": 0.0, "ratio": 1.0, "notes": float(len(notes))}
    if len(notes) < FEEL_MIN_NOTES or time_signature[1] != 4:
        return "binary", info
    quarter_per_grid_beat = grid.units_per_beat / float(UNITS_PER_QUARTER)
    fracs: list[float] = []
    for note in notes:
        pos = grid.position(note.start) * quarter_per_grid_beat
        fracs.append(pos - math.floor(pos))

    def mse(step: float) -> float:
        total = 0.0
        for f in fracs:
            x = f / step
            d = abs(x - round(x)) * step
            total += d * d
        return total / len(fracs)

    mse_binary = mse(0.25)
    mse_ternary = mse(1.0 / 3.0)
    ratio = mse_ternary / mse_binary if mse_binary > 1e-12 else 1.0
    info.update({"binaryMse": mse_binary, "ternaryMse": mse_ternary, "ratio": ratio})
    if mse_ternary <= FEEL_TERNARY_RATIO * mse_binary:
        return "ternary", info
    return "binary", info


def quantize_rows(
    pairs: list[tuple[Note, tuple[int, int]]],
    grid: "BeatGrid",
    counts: dict[str, int] | None = None,
    feel: str | None = None,
) -> list[dict]:
    """Snap every note onto the song's own beat grid.

    Normal notes stay on the 16th grid (or, when the song's feel is ternary,
    on the triplet-eighth grid) with at least one grid step of duration so
    Dettato's 70-90ms blips cannot litter the score with 32nd notes and
    rests. Only explicit ornaments (grace notes, hammer/pull-offs and slides)
    may keep the finer grid (32nd or triplet-16th) when they are genuinely
    shorter than the normal step.
    """
    ternary = (feel or getattr(grid, "feel", "binary")) == "ternary"
    snap = TERNARY_SNAP if ternary else BINARY_SNAP
    fine = TERNARY_FINE if ternary else BINARY_FINE
    rows: list[dict] = []
    for note, (string, fret) in pairs:
        if note.absorbed:
            continue
        u_start = grid.position(note.start) * grid.units_per_beat
        u_end = grid.position(note.end) * grid.units_per_beat
        ornament = bool(
            note.grace or note.hammer or note.slide
            or note.slide_in or note.slide_out
        )
        if ornament and u_end - u_start < snap:
            # Explicit ornament shorter than a normal step: keep fine resolution.
            start = _round_u(u_start / fine) * fine
            end = max(start + fine, _round_u(u_end / fine) * fine)
        else:
            start = _round_u(u_start / snap) * snap
            end = max(start + snap, _round_u(u_end / snap) * snap)
        rows.append({
            "note": note,
            "start": start,
            "end": end,
            "string": string,
            "fret": fret,
            "grace": note.grace,
            "flag": "h" if note.hammer else ("sl" if note.slide else None),
            "slide_in": note.slide_in,
            "slide_out": note.slide_out,
            "tied": False,
        })

    timeline = [row for row in rows if not row["grace"]]

    # Hammer/slide pairs were contiguous in the performance; keep them
    # contiguous on the grid too, and never leave a rest or a grace beat
    # between an origin and its destination (alphaTab links {h}/{sl} to the
    # next note on the same string, so anything in between steals the link).
    timeline_idx = [i for i, row in enumerate(rows) if not row["grace"]]
    for i, j in zip(timeline_idx, timeline_idx[1:]):
        row, nxt = rows[i], rows[j]
        if row["flag"] not in ("h", "sl"):
            continue
        if any(rows[m]["grace"] for m in range(i + 1, j)):
            row["flag"] = None
            continue
        if nxt["start"] > row["end"]:
            nxt["start"] = row["end"]
            if nxt["end"] <= nxt["start"]:
                nxt["end"] = nxt["start"] + 1

    # Keep the grid monophonic too: a note squeezed into the same slot as its
    # predecessor moves later instead of overwriting it. Normal notes move to
    # the next 16th slot and keep at least a 16th duration; explicit ornaments
    # may still occupy a 32nd slot.
    for prev, row in zip(timeline, timeline[1:]):
        ornament = bool(
            row["grace"] or row["flag"] or row.get("slide_in")
            or row.get("slide_out")
        )
        prev_ornament = bool(
            prev["grace"] or prev["flag"] or prev.get("slide_in")
            or prev.get("slide_out")
        )
        if row["start"] <= prev["start"]:
            if ornament or prev_ornament:
                row["start"] = prev["start"] + fine
            else:
                row["start"] = (prev["start"] // snap + 1) * snap
        if row["end"] <= row["start"]:
            row["end"] = row["start"] + (fine if ornament else snap)
        # Monophonic on the grid: a new onset cuts the previous note, so an
        # overlap cannot leave the previous row longer than the gap to here.
        # Without this, the emitter's cursor truncation can produce lengths
        # that no note value (especially triplet values) can represent.
        if row["start"] > prev["start"] and prev["end"] > row["start"]:
            prev["end"] = row["start"]

    if counts is None:
        return rows

    # Velocity-driven articulations, judged against the song's own dynamics:
    # ghost/dead notes sit far below the typical (median) attack. A fixed
    # percentile would mechanically flag a fixed share of every song.
    velocities = [row["note"].velocity for row in timeline]
    median_v = _percentile(velocities, 50)
    p95 = _percentile(velocities, 95)
    for row in timeline:
        if row["flag"]:
            continue
        velocity = row["note"].velocity
        if velocity <= median_v * DEAD_RATIO and row["end"] - row["start"] <= snap:
            row["flag"] = "x"
            counts["dead"] += 1
        elif velocity <= median_v * GHOST_RATIO:
            row["flag"] = "g"
            counts["ghost"] += 1
        elif p95 >= median_v + 15 and velocity >= p95:
            row["flag"] = "ac"
            counts["accent"] += 1
    return rows


MIN_DOWNBEAT_CHAIN_EDGES = 4


class BeatGrid:
    """Map seconds to beat positions on a regularised beat grid.

    Beat This! timestamps follow the performance, but they can contain extra
    half-beat entries between quarter notes and their spacing drifts slowly
    away from the rounded ``beatPeriod`` in tempo.json. Assigning slots by
    ``round((t - anchor) / period)`` accumulates that drift until beats cross
    slot boundaries, creating phantom gaps/folds that shift everything later
    by one or more beats. Walk the sorted beats in order instead: only fold an
    entry that is clearly a duplicate/ornament close to its predecessor, keep
    the real beats as consecutive slots, and interpolate only genuine gaps.

    Downbeats are then used to anchor the bar phase. A run of at least four
    consecutive downbeats that follow each other by the detected meter's grid
    beats per bar (e.g. four for 4/4, three for 3/4, two for 6/8 on dotted
    quarters) is treated as a trusted bar chain. Its first downbeat is snapped
    to a whole-bar slot and its following downbeats stay one bar apart, so slow
    slot drift and intro/pickup phase errors cannot shift the whole rest of the
    score. Gaps between chains (and the regions before/after them) keep their
    local beat spacing when it already lands whole bars apart, and are
    interpolated between trusted bar anchors otherwise.

    ``position`` can be slightly negative for pickup notes; the emitter adds
    whole lead bars so those notes still land before the first downbeat.
    """

    def __init__(
        self,
        tempo: dict | None,
        notes: list[Note],
        bpm: float,
        time_signature: tuple[int, int] = DEFAULT_TIME_SIGNATURE,
        grid_beats_per_bar: int | None = None,
    ):
        tempo = tempo or {}
        self.time_signature = time_signature
        # Score ticks (quarter = UNITS_PER_QUARTER) per bar.
        self.bar_units = float(bar_units_for(time_signature) or 96)
        self.beats_per_bar = int(grid_beats_per_bar or time_signature[0])
        if self.beats_per_bar <= 0:
            self.beats_per_bar = time_signature[0]
        # Score ticks represented by one Beat This! grid beat.
        self.units_per_beat = self.bar_units / float(self.beats_per_bar)
        # Filled by detect_rhythm_feel() / main(); the straight 16th grid is
        # the default so standalone callers keep the previous behaviour.
        self.feel = "binary"
        self.snap_units = BINARY_SNAP
        self.fine_units = BINARY_FINE
        self.period = float(
            tempo.get("beatPeriod") or (60.0 / bpm if bpm else 0.5)
        )
        raw_beats = sorted(float(x) for x in (tempo.get("beats") or []))
        raw_downbeats = [float(x) for x in (tempo.get("downbeats") or [])]
        earliest = min((note.start for note in notes), default=0.0)

        diffs = [b - a for a, b in zip(raw_beats, raw_beats[1:]) if b > a]
        if diffs:
            ordered_diffs = sorted(diffs)
            beat_step = ordered_diffs[len(ordered_diffs) // 2]
        else:
            beat_step = self.period
        if beat_step <= 0:
            beat_step = self.period

        anchor = raw_downbeats[0] if raw_downbeats else (
            raw_beats[0] if raw_beats else earliest
        )
        # Bass-only files can open with a long silence, and Beat This! then
        # starts its beat list only when the bass enters. Keeping that literal
        # anchor would make bar 1 begin at the entrance and silently delete the
        # intro. Extend the detected bar grid backwards instead (same phase,
        # whole bars), so those empty measures stay in the score.
        if (raw_beats or raw_downbeats) and beat_step > 0 and anchor > 0:
            bar_span = beat_step * float(self.beats_per_bar)
            anchor -= math.floor(anchor / bar_span) * bar_span
        self.anchor = anchor

        self.beat_times: list[float] = []
        self.beat_indices: list[int] = []
        self.folded = 0
        self.filled = 0
        if len(raw_beats) < 2 or beat_step <= 0:
            return

        # Sequential slot assignment: a beat is a duplicate/ornament only when
        # it arrives much earlier than the locally expected beat spacing. Real
        # beats keep their temporal order even while their interval drifts
        # relative to the rounded beatPeriod.
        min_sep = 0.55 * beat_step
        kept_beats: list[float] = []
        for t in raw_beats:
            if kept_beats and t - kept_beats[-1] < min_sep:
                self.folded += 1
                continue
            kept_beats.append(t)
        if len(kept_beats) < 2:
            return

        # Keep the first detected beat at the slot it would occupy relative to
        # the (possibly back-extended) anchor. That preserves leading empty
        # bars when Beat This! starts its list only at the bass entrance.
        base_slot = int(round((kept_beats[0] - anchor) / beat_step))
        seq_slots = [base_slot]
        for prev_t, t in zip(kept_beats, kept_beats[1:]):
            step = max(1, int(round((t - prev_t) / beat_step)))
            if step > 1:
                self.filled += step - 1
            seq_slots.append(seq_slots[-1] + step)

        # Match downbeats to kept beats and find runs of downbeats that are
        # consistently one detected bar apart. These chains are trustworthy
        # enough to (re)anchor the bar phase later in the song.
        align_tol = max(0.015, 0.05 * beat_step)
        aligned: list[int | None] = []
        for d in raw_downbeats:
            j = bisect.bisect_left(kept_beats, d)
            best_k: int | None = None
            best_err: float | None = None
            for k in (j - 1, j):
                if 0 <= k < len(kept_beats):
                    err = abs(kept_beats[k] - d)
                    if best_err is None or err < best_err:
                        best_err, best_k = err, k
            aligned.append(
                best_k if best_err is not None and best_err <= align_tol else None
            )

        reliable_edges: list[bool] = []
        for i in range(len(raw_downbeats) - 1):
            ka, kb = aligned[i], aligned[i + 1]
            ok = False
            if ka is not None and kb is not None:
                span = raw_downbeats[i + 1] - raw_downbeats[i]
                ratio = span / (float(self.beats_per_bar) * beat_step)
                if (
                    seq_slots[kb] - seq_slots[ka] == self.beats_per_bar
                    and 0.85 <= ratio <= 1.15
                ):
                    ok = True
            reliable_edges.append(ok)

        chains: list[list[int]] = []
        i = 0
        while i < len(reliable_edges):
            if reliable_edges[i]:
                j = i
                while j < len(reliable_edges) and reliable_edges[j]:
                    j += 1
                if j - i >= MIN_DOWNBEAT_CHAIN_EDGES:
                    chains.append(list(range(i, j + 1)))
                i = j
            else:
                i += 1

        # Anchors are (kept-beat index, bar-aligned position, downbeat time).
        anchors: list[tuple[int, int, float]] = []
        for chain in chains:
            first_di = chain[0]
            ka = aligned[first_di]
            if ka is None:
                continue
            if not anchors:
                # Snap the first trusted chain to a whole-bar slot. On an
                # exact halfway tie pick the earlier bar so pickup notes stay
                # at the end of the preceding bar.
                bpb = self.beats_per_bar
                q, r = divmod(seq_slots[ka], bpb)
                if r > bpb / 2.0:
                    q += 1
                pos = bpb * q
            else:
                prev_k, prev_pos, prev_time = anchors[-1]
                if ka <= prev_k:
                    continue
                delta = raw_downbeats[first_di] - prev_time
                nbars = max(
                    1,
                    int(
                        math.floor(
                            delta / (float(self.beats_per_bar) * beat_step) + 0.5
                        )
                    ),
                )
                pos = prev_pos + self.beats_per_bar * nbars
            anchors.append((ka, pos, raw_downbeats[first_di]))
            for di in chain[1:]:
                k = aligned[di]
                if k is None:
                    continue
                pos += self.beats_per_bar
                anchors.append((k, pos, raw_downbeats[di]))

        positions: dict[int, int] = {}
        if anchors:
            first_k, first_pos, _ = anchors[0]
            shift = first_pos - seq_slots[first_k]
            for k in range(first_k):
                positions[k] = seq_slots[k] + shift

            for ai, (ka, pa, _) in enumerate(anchors):
                positions[ka] = pa
                if ai + 1 >= len(anchors):
                    continue
                kb, pb, _ = anchors[ai + 1]
                pos_delta = pb - pa
                slot_delta = seq_slots[kb] - seq_slots[ka]
                if slot_delta == pos_delta:
                    # Phase already matches between anchors: keep every local
                    # beat and its slot spacing intact.
                    for k in range(ka + 1, kb):
                        positions[k] = pa + (seq_slots[k] - seq_slots[ka])
                # Otherwise omit beats from this out-of-phase gap and let
                # position() interpolate linearly in time between the anchors.

            last_k, last_pos, _ = anchors[-1]
            shift = last_pos - seq_slots[last_k]
            for k in range(last_k + 1, len(kept_beats)):
                positions[k] = seq_slots[k] + shift
        else:
            for k in range(len(kept_beats)):
                positions[k] = seq_slots[k]

        self.beat_times = [kept_beats[k] for k in sorted(positions)]
        self.beat_indices = [positions[k] for k in sorted(positions)]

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
        return (
            self.beat_indices[i]
            + (self.beat_indices[i + 1] - self.beat_indices[i])
            * (t - start)
            / span
        )

    def time_at_position(self, position: float) -> float:
        """Inverse of ``position``: beat position back to audio seconds.

        Used to persist each rendered master bar's real start time so the
        stem preview can follow the recording instead of a constant-BPM grid.
        """
        if not self.beat_times:
            return self.anchor + position * self.period

        if position <= self.beat_indices[0]:
            return self.beat_times[0] + (
                position - self.beat_indices[0]
            ) * self.period
        if position >= self.beat_indices[-1]:
            return self.beat_times[-1] + (
                position - self.beat_indices[-1]
            ) * self.period

        i = bisect.bisect_right(self.beat_indices, position) - 1
        if i < 0:
            return self.beat_times[0]
        if i >= len(self.beat_indices) - 1:
            return self.beat_times[-1]
        p0 = self.beat_indices[i]
        p1 = self.beat_indices[i + 1]
        t0 = self.beat_times[i]
        if p1 <= p0:
            return t0
        t1 = self.beat_times[i + 1]
        return t0 + (position - p0) * (t1 - t0) / (p1 - p0)


def _tex_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def to_alphatex(
    rows: list[dict],
    tuning: list[int],
    bpm: float,
    title: str,
    artist: str,
    key_token: str,
    time_signature: tuple[int, int] = DEFAULT_TIME_SIGNATURE,
) -> str:
    high_to_low = list(reversed(tuning))
    ts_beats, ts_unit = time_signature
    bar_len = bar_units_for(time_signature)
    if bar_len <= 0:
        ts_beats, ts_unit = DEFAULT_TIME_SIGNATURE
        bar_len = bar_units_for(DEFAULT_TIME_SIGNATURE)
    lines = [
        f'\\title "{_tex_string(title)}"',
        f'\\artist "{_tex_string(artist)}"',
        f"\\tempo {int(math.floor(bpm + 0.5))}",
        f"\\ts ({ts_beats} {ts_unit})",
        # alphaTex's \ks token encodes both tonic and mode, e.g. "dmajor" or
        # "aminor". The score is transposed so accidentals match the notes.
        f"\\ks {key_token}",
        f"\\tuning ({' '.join(midi_name(p) for p in high_to_low)})",
        '\\track ("Bass" "Bass") { instrument electricbassfinger }',
        # Bass parts belong on the bass (F) clef. alphaTab inherits the clef
        # for all following bars, so one directive is enough.
        "\\clef bass",
    ]

    timeline = [row for row in rows if not row["grace"]]
    if not timeline:
        return "\n".join(lines) + "\n"

    # Pickup notes can sit before the first downbeat. Add whole lead bars so
    # every bar starts on a downbeat instead of dropping those notes.
    min_start = min(row["start"] for row in timeline)
    lead = max(0, math.ceil(-min_start / bar_len)) * bar_len
    if lead:
        for row in rows:
            row["start"] += lead
            row["end"] += lead

    last_unit = max(row["end"] for row in timeline)
    total_bars = max(1, math.ceil(last_unit / bar_len))
    bar = 0
    i = 0
    pending_graces: list[dict] = []
    while bar < total_bars:
        bar_start = bar * bar_len
        bar_end = bar_start + bar_len
        cursor = bar_start
        tokens: list[str] = []

        while i < len(rows):
            row = rows[i]
            if row["grace"]:
                # Grace beats take no score time; they are glued to the main
                # note that follows them.
                pending_graces.append(row)
                i += 1
                continue
            start, end = row["start"], row["end"]
            if start >= bar_end - 1e-6:
                break
            if end <= bar_start + 1e-6:
                i += 1
                continue
            s = max(start, cursor)
            e = min(end, bar_end)
            if s > cursor + 1e-6:
                gap = int(round(s - cursor))
                if gap > 0:
                    tokens += emit_rest(gap)
                    cursor += gap
            if pending_graces:
                # Grace beats take no score time; they sit between the rest
                # and their main note, right where the ornament was played.
                tokens += [emit_grace(grace) for grace in pending_graces]
                pending_graces = []
            length = int(round(e - cursor))
            if length <= 0:
                # Too short after snapping: borrow the next 32nd if possible.
                if cursor + 1 <= bar_end + 1e-6:
                    length = 1
                else:
                    if end <= bar_end + 1e-6:
                        i += 1
                    break
            crosses = end > bar_end + 1e-6
            tokens += emit_note(row, length, crosses)
            cursor += length
            if end <= bar_end + 1e-6:
                i += 1
            else:
                # Carry the note into the next bar as a tie, not a new attack.
                rows[i] = {**row, "start": bar_end, "tied": True, "flag": None}
                break

        if cursor < bar_end - 1e-6:
            gap = int(round(bar_end - cursor))
            if gap > 0:
                tokens += emit_rest(gap)
        lines.append(" ".join(tokens) + " |")
        bar += 1

    return "\n".join(lines) + "\n"


def score_bar_start_seconds(
    rows: list[dict],
    grid: BeatGrid,
    time_signature: tuple[int, int] = DEFAULT_TIME_SIGNATURE,
) -> list[float]:
    """Real audio start time for each emitted master bar.

    Mirrors ``to_alphatex``'s lead-bar shift and bar count, then maps every
    score bar position back through BeatGrid to seconds on the recording.
    """
    ts_beats, ts_unit = time_signature
    bar_len = bar_units_for(time_signature)
    if bar_len <= 0:
        ts_beats, ts_unit = DEFAULT_TIME_SIGNATURE
        bar_len = bar_units_for(DEFAULT_TIME_SIGNATURE)
    timeline = [row for row in rows if not row["grace"]]
    if not timeline:
        return []
    min_start = min(row["start"] for row in timeline)
    lead = max(0, math.ceil(-min_start / bar_len)) * bar_len
    last_unit = max(row["end"] for row in timeline)
    total_bars = max(1, math.ceil(last_unit / bar_len))
    times: list[float] = []
    for bar in range(total_bars):
        grid_units = bar * bar_len - lead
        beat_position = grid_units / grid.units_per_beat
        times.append(round(grid.time_at_position(beat_position), 4))
    return times


def write_score_bar_start_seconds(
    tempo_path: Path, tempo: dict, bar_times: list[float]
) -> None:
    """Persist the score timeline into the existing tempo.json atomically."""
    updated = dict(tempo)
    updated["scoreBarStartSeconds"] = bar_times
    tmp = tempo_path.with_name(tempo_path.name + ".tmp")
    tmp.write_text(
        json.dumps(updated, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    os.replace(tmp, tempo_path)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("midi", type=Path)
    ap.add_argument("-o", "--output", type=Path, default=None)
    ap.add_argument("--title", default="")
    ap.add_argument("--artist", default="")
    ap.add_argument("--tuning", default="4", choices=sorted(TUNINGS))
    ap.add_argument(
        "--max-fret",
        type=int,
        default=24,
        help="highest fret the instrument can play (default 24)",
    )
    ap.add_argument("--track", default="bass", help="track name filter, empty = all")
    ap.add_argument(
        "--audio",
        type=Path,
        default=None,
        help="isolated bass stem audio used to detect directional slide-ins "
        "and no-destination slide-outs from the pitch contour",
    )
    ap.add_argument("--bpm", type=float, default=None, help="override detected tempo")
    ap.add_argument(
        "--tempo-json",
        type=Path,
        default=None,
        help="Beat This! tempo.json with beat/downbeat timestamps for bar alignment",
    )
    ap.add_argument(
        "--time-signature",
        default=None,
        help="override time signature such as 4/4, 3/4, 5/4, 6/8 (default: read from tempo-json, else 4/4)",
    )
    ap.add_argument(
        "--beats-per-bar",
        type=int,
        default=None,
        help="Beat This! grid beats per bar (e.g. 2 for 6/8 on dotted-quarter beats); "
        "default: read from tempo-json",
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
    ap.add_argument(
        "--plain",
        action="store_true",
        help="disable articulation detection (hammer/pull, slides, grace notes, "
        "ghost/dead notes) - useful for A/B comparison",
    )
    ap.add_argument(
        "--feel",
        choices=("auto", "binary", "ternary"),
        default="auto",
        help="rhythm grid: auto detects straight 16ths vs triplet/swing feel "
        "from the performance onsets (default auto)",
    )
    ap.add_argument(
        "--sync-only",
        action="store_true",
        help="only compute and write scoreBarStartSeconds into --tempo-json",
    )
    args = ap.parse_args()
    if args.sync_only and not args.tempo_json:
        raise SystemExit("--sync-only requires --tempo-json")

    notes, midi_bpm = parse_notes(args.midi, args.track or None)
    source_notes = len(notes)
    tempo: dict | None = None
    if args.tempo_json:
        try:
            tempo = json.loads(args.tempo_json.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"tempo-json ignored: {exc}", file=sys.stderr)
    bpm = args.bpm or (float(tempo["bpm"]) if tempo and tempo.get("bpm") else midi_bpm)

    time_signature = DEFAULT_TIME_SIGNATURE
    grid_beats_per_bar: int | None = None
    if tempo:
        parsed = parse_time_signature(tempo.get("timeSignature"))
        if parsed:
            time_signature = parsed
        raw_grid = tempo.get("gridBeatsPerBar")
        if isinstance(raw_grid, (int, float)) and int(raw_grid) > 0:
            grid_beats_per_bar = int(raw_grid)
    if args.time_signature:
        parsed = parse_time_signature(args.time_signature)
        if not parsed:
            raise SystemExit(f"unsupported time signature: {args.time_signature!r}")
        time_signature = parsed
    if args.beats_per_bar is not None:
        if args.beats_per_bar <= 0:
            raise SystemExit("--beats-per-bar must be positive")
        grid_beats_per_bar = args.beats_per_bar
    elif grid_beats_per_bar is None:
        # Without a detected grid, assume quarter-note tactus except 6/8,
        # whose usual two dotted-quarter beats per bar are the safe default.
        if time_signature == (6, 8):
            grid_beats_per_bar = 2
        else:
            grid_beats_per_bar = time_signature[0]
    print(
        f"meter: {time_signature[0]}/{time_signature[1]} "
        f"({grid_beats_per_bar} grid beat(s)/bar)",
        file=sys.stderr,
    )

    notes, filtered_silent_notes = (
        drop_silent_notes(notes, args.audio) if args.audio else (notes, 0)
    )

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
    notes, dropped_notes = drop_out_of_range(notes, tuning, args.max_fret)
    notes, filtered_micro_notes = drop_micro_notes(notes)
    # Recompute gaps before gap-based filters: dropping a note above must not
    # leave the next note judged against a vanished predecessor.
    reflow_notes(notes)
    notes, filtered_high_notes = drop_suspicious_high_notes(notes, tuning)
    reflow_notes(notes)
    notes, filtered_bleed_notes = drop_bleed_notes(notes)
    reflow_notes(notes)
    audio_counts = {"overtones": 0, "pitchFixed": 0, "recovered": 0}
    if args.audio and not args.plain:
        notes, cleanup_counts = audio_cleanup_notes(
            notes, args.audio, score_transpose=delta, tuning=tuning
        )
        audio_counts.update(cleanup_counts)
    grid = BeatGrid(
        tempo,
        notes,
        bpm,
        time_signature=time_signature,
        grid_beats_per_bar=grid_beats_per_bar,
    )
    if args.feel == "auto":
        feel, feel_info = detect_rhythm_feel(notes, grid, time_signature)
    else:
        feel = args.feel
        _, feel_info = detect_rhythm_feel(notes, grid, time_signature)
    grid.feel = feel
    grid.snap_units = TERNARY_SNAP if feel == "ternary" else BINARY_SNAP
    grid.fine_units = TERNARY_FINE if feel == "ternary" else BINARY_FINE
    print(
        f"rhythm feel: {feel} (onset grid fit ratio "
        f"{feel_info['ratio']:.2f}, notes {int(feel_info['notes'])})",
        file=sys.stderr,
    )
    if args.audio and not args.plain:
        notes, recovered = recover_audio_onsets(
            notes,
            grid,
            args.audio,
            score_transpose=delta,
            tuning=tuning,
            max_fret=args.max_fret,
        )
        audio_counts["recovered"] = recovered
    if grid.folded or grid.filled:
        print(
            f"beat grid: folded {grid.folded} duplicate beat(s), "
            f"filled {grid.filled} gap slot(s)",
            file=sys.stderr,
        )
    frets = assign_fret(notes, tuning, args.max_fret)
    pairs: list[tuple[Note, tuple[int, int]]] = list(zip(notes, frets))
    counts: dict[str, int] = {}
    if not args.plain:
        slide_in_hints: dict[int, str] = {}
        slide_out_hints: dict[int, str] = {}
        if args.audio:
            try:
                slide_in_hints, slide_out_hints = detect_audio_slides(
                    notes, args.audio, score_transpose=delta
                )
                print(
                    f"audio slides: {len(slide_in_hints)} in, "
                    f"{len(slide_out_hints)} out ({args.audio.name})",
                    file=sys.stderr,
                )
            except Exception as exc:  # noqa: BLE001 - audio hints are optional
                print(f"audio slide analysis skipped: {exc}", file=sys.stderr)
        # Second fingering pass: steer probable hammer/pull and slide pairs
        # onto the same string so the articulation marks are actually playable.
        bonus = articulation_candidates(notes, slide_in_hints)
        avoid_open = set(slide_in_hints) | set(slide_out_hints)
        if bonus or avoid_open:
            frets = assign_fret(
                notes,
                tuning,
                args.max_fret,
                pair_bonus=bonus,
                avoid_open=avoid_open,
            )
            pairs = list(zip(notes, frets))
        pairs, counts = detect_articulations(
            pairs, grid, slide_in_hints, slide_out_hints
        )
    rows = quantize_rows(pairs, grid, counts=None if args.plain else counts)
    bar_times = score_bar_start_seconds(rows, grid, time_signature)
    if args.sync_only:
        if tempo is None:
            tempo = {}
        write_score_bar_start_seconds(args.tempo_json, tempo, bar_times)
        print(f"wrote scoreBarStartSeconds ({len(bar_times)} bars) to {args.tempo_json}")
        return
    tex = to_alphatex(
        rows,
        tuning,
        bpm,
        args.title,
        args.artist,
        target_key[2],
        time_signature=time_signature,
    )
    if args.output and args.tempo_json and tempo is not None:
        write_score_bar_start_seconds(args.tempo_json, tempo, bar_times)

    kept = [pair[0] for pair in pairs if not pair[0].absorbed]
    if args.stats_json:
        bars = sum(1 for line in tex.splitlines() if line.rstrip().endswith("|"))
        stats = {
            "notes": len(kept),
            "bars": bars,
            "bpm": round(float(bpm), 2),
            "timeSignature": f"{time_signature[0]}/{time_signature[1]}",
            "gridBeatsPerBar": grid.beats_per_bar,
            "key": target_key[0],
            "keyMode": target_key[3],
            "keyToken": target_key[2],
            "sourceKey": source_key[0],
            "sourceKeyMode": source_key[3],
            "transposeSemitones": delta,
            "droppedNotes": dropped_notes,
            "filteredMicroNotes": filtered_micro_notes,
            "filteredSilentNotes": filtered_silent_notes,
            "filteredHighNotes": filtered_high_notes,
            "filteredBleedNotes": filtered_bleed_notes,
            "sourceNotes": source_notes,
            "recoveredNotes": audio_counts["recovered"],
            "pitchLow": min((n.pitch for n in kept), default=None),
            "pitchHigh": max((n.pitch for n in kept), default=None),
            "pitchLowName": midi_name(min((n.pitch for n in kept))) if kept else None,
            "pitchHighName": midi_name(max((n.pitch for n in kept))) if kept else None,
            "tuning": args.tuning,
            "maxFret": args.max_fret,
            "beatGrid": {"folded": grid.folded, "filled": grid.filled},
            "rhythmFeel": feel,
            "rhythmFeelRatio": round(feel_info["ratio"], 3),
            "articulations": counts,
            "audioCleanup": audio_counts,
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
            f"wrote {args.output} ({len(kept)} notes, {bpm:.1f} BPM, "
            f"{target_key[0]} {target_key[3]})"
            + (
                f"; articulations: {counts}" if counts else ""
            )
        )
    else:
        print(tex)


if __name__ == "__main__":
    main()