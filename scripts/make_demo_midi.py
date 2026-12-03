#!/usr/bin/env python3
"""Generate a small synthetic bass MIDI for pipeline smoke tests."""

from pathlib import Path

import mido

BPM = 100
TPB = 480
OUT = Path(__file__).resolve().parents[1] / "data" / "output" / "_demo.mid"

# One bar = 4 beats. A simple pop/rock-ish bass line.
PATTERN = [
    # (start_beat, length_beats, midi_pitch)
    (0.0, 0.5, 28), (0.5, 0.5, 28), (1.0, 0.5, 31), (1.5, 0.5, 28),
    (2.0, 0.5, 33), (2.5, 0.5, 31), (3.0, 0.5, 28), (3.5, 0.5, 35),
]


def main() -> None:
    mid = mido.MidiFile(ticks_per_beat=TPB)
    track = mido.MidiTrack()
    mid.tracks.append(track)
    track.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(BPM), time=0))
    track.append(mido.MetaMessage("track_name", name="electric_bass", time=0))

    events: list[tuple[int, int, mido.Message]] = []
    for bar in range(8):
        for start, length, pitch in PATTERN:
            on = int((bar * 4 + start) * TPB)
            off = int((bar * 4 + start + length) * TPB)
            events.append((on, 1, mido.Message("note_on", note=pitch, velocity=96)))
            events.append((off, 0, mido.Message("note_off", note=pitch, velocity=0)))

    events.sort(key=lambda e: (e[0], e[1]))
    last = 0
    for tick, _, msg in events:
        track.append(msg.copy(time=tick - last))
        last = tick
    track.append(mido.MetaMessage("end_of_track", time=0))

    OUT.parent.mkdir(parents=True, exist_ok=True)
    mid.save(OUT)
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()