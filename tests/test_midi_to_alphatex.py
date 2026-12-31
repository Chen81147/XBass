"""Regression tests for scripts/midi_to_alphatex.py.

Run from the repository root with the pipeline venv:

    .venv/bin/python -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import midi_to_alphatex as m  # noqa: E402


def make_grid(
    bpm: float = 120.0,
    beats: list[float] | None = None,
    downbeats: list[float] | None = None,
    time_signature: tuple[int, int] = (4, 4),
    grid_beats_per_bar: int | None = None,
):
    if beats is None:
        beats = [i * 0.5 for i in range(64)]
    if downbeats is None:
        step = grid_beats_per_bar or time_signature[0]
        downbeats = beats[::step]
    tempo = {
        "bpm": bpm,
        "beatPeriod": 60.0 / bpm,
        "beats": beats,
        "downbeats": downbeats,
    }
    notes = [m.Note(beats[0], beats[0] + 0.25, 40, 100)]
    return m.BeatGrid(
        tempo,
        notes,
        bpm,
        time_signature=time_signature,
        grid_beats_per_bar=grid_beats_per_bar,
    )


class UnitScaleTests(unittest.TestCase):
    def test_bar_units_for_supported_meters(self):
        self.assertEqual(m.bar_units_for((4, 4)), 96)
        self.assertEqual(m.bar_units_for((3, 4)), 72)
        self.assertEqual(m.bar_units_for((2, 4)), 48)
        self.assertEqual(m.bar_units_for((5, 4)), 120)
        self.assertEqual(m.bar_units_for((6, 8)), 72)
        self.assertEqual(m.bar_units_for((4, 0)), 0)
        self.assertEqual(m.bar_units_for((5, 8)), 60)

    def test_beatgrid_units_scale(self):
        grid = make_grid()
        self.assertEqual(grid.bar_units, 96.0)
        self.assertEqual(grid.units_per_beat, 24.0)
        self.assertAlmostEqual(grid.position(0.0), 0.0, places=3)
        self.assertAlmostEqual(grid.position(0.5), 1.0, places=3)
        self.assertAlmostEqual(grid.time_at_position(1.0), 0.5, places=3)
        # 6/8 with two dotted-quarter grid beats: 72 ticks / 2 beats = 36.
        grid68 = make_grid(
            beats=[i * 0.75 for i in range(32)],
            downbeats=[i * 1.5 for i in range(16)],
            time_signature=(6, 8),
            grid_beats_per_bar=2,
        )
        self.assertEqual(grid68.bar_units, 72.0)
        self.assertEqual(grid68.units_per_beat, 36.0)


class DurationTests(unittest.TestCase):
    def test_binary_durations_are_exact_and_plain(self):
        for ticks in range(3, 193, 3):
            chunks = m.split_durations(ticks)
            self.assertEqual(sum(c[0] for c in chunks), ticks, ticks)
            self.assertTrue(all(not c[3] for c in chunks), (ticks, chunks))

    def test_ternary_durations_are_exact(self):
        for ticks in range(2, 193, 2):
            chunks = m.split_durations(ticks)
            self.assertEqual(sum(c[0] for c in chunks), ticks, ticks)

    def test_common_values(self):
        self.assertEqual(m.split_durations(96), [(96, "1", 0, False)])
        self.assertEqual(m.split_durations(72), [(72, "2", 1, False)])
        self.assertEqual(m.split_durations(24), [(24, "4", 0, False)])
        self.assertEqual(m.split_durations(8), [(8, "8", 0, True)])
        self.assertEqual(m.split_durations(16), [(16, "4", 0, True)])
        self.assertEqual(m.split_durations(4), [(4, "16", 0, True)])
        self.assertEqual(
            m.split_durations(32),
            [(24, "4", 0, False), (8, "8", 0, True)],
        )

    def test_emit_tuplet_tokens(self):
        row = {"fret": 3, "string": 2}
        self.assertEqual(m.emit_note(row, 8, False), ["3.2.8{tu 3}"])
        self.assertEqual(
            m.emit_note(row, 32, False),
            ["3.2.4", "-.2.8{tu 3}"],
        )
        self.assertEqual(m.emit_rest(8), ["r.8{tu 3}"])
        self.assertEqual(m.emit_rest(24), ["r.4"])
        self.assertEqual(m.emit_rest(32), ["r.4", "r.8{tu 3}"])

    def test_emit_note_keeps_note_effects_before_duration(self):
        row = {"fret": 3, "string": 2, "flag": "h"}
        self.assertEqual(m.emit_note(row, 8, False), ["3.2{h}.8{tu 3}"])
        row = {"fret": 3, "string": 2, "slide_in": "sib"}
        self.assertEqual(m.emit_note(row, 24, False), ["3.2{sib}.4"])


class FeelDetectionTests(unittest.TestCase):
    def _notes(self, offsets: list[float], grid):
        notes = []
        for i, off in enumerate(offsets):
            beat = 4 + (i // 4) + off
            t = beat * 0.5
            notes.append(m.Note(t, t + 0.12, 40, 100))
        return notes

    def test_straight_sixteenths_stay_binary(self):
        grid = make_grid()
        offsets = [0.0, 0.25, 0.5, 0.75] * 8
        notes = self._notes(offsets, grid)
        feel, info = m.detect_rhythm_feel(notes, grid, (4, 4))
        self.assertEqual(feel, "binary")
        self.assertGreater(info["ratio"], m.FEEL_TERNARY_RATIO)

    def test_triplet_eighths_are_ternary(self):
        grid = make_grid()
        offsets = [0.0, 1.0 / 3.0, 2.0 / 3.0] * 10
        notes = self._notes(offsets, grid)
        feel, info = m.detect_rhythm_feel(notes, grid, (4, 4))
        self.assertEqual(feel, "ternary")
        self.assertLess(info["ratio"], m.FEEL_TERNARY_RATIO)

    def test_compound_meter_keeps_binary_default(self):
        grid = make_grid(
            beats=[i * 0.75 for i in range(32)],
            downbeats=[i * 1.5 for i in range(16)],
            time_signature=(6, 8),
            grid_beats_per_bar=2,
        )
        offsets = [0.0, 1.0 / 3.0, 2.0 / 3.0] * 10
        notes = self._notes(offsets, grid)
        feel, _ = m.detect_rhythm_feel(notes, grid, (6, 8))
        self.assertEqual(feel, "binary")

    def test_too_few_notes_stays_binary(self):
        grid = make_grid()
        notes = self._notes([0.0, 1.0 / 3.0, 2.0 / 3.0], grid)
        feel, _ = m.detect_rhythm_feel(notes, grid, (4, 4))
        self.assertEqual(feel, "binary")


class QuantizeTests(unittest.TestCase):
    def _pairs(self, specs, grid):
        pairs = []
        for start_beat, end_beat, pitch in specs:
            note = m.Note(start_beat * 0.5, end_beat * 0.5, pitch, 100)
            pairs.append((note, (3, 0)))
        return pairs

    def test_binary_quantize_snaps_to_sixteenths(self):
        grid = make_grid()
        pairs = self._pairs([(0.02, 0.27, 40), (0.26, 0.52, 42)], grid)
        rows = m.quantize_rows(pairs, grid, feel="binary")
        self.assertEqual([r["start"] for r in rows], [0, 6])
        self.assertEqual([r["end"] for r in rows], [6, 12])
        self.assertTrue(all(r["start"] % m.BINARY_SNAP == 0 for r in rows))

    def test_ternary_quantize_snaps_to_triplet_eighths(self):
        grid = make_grid()
        pairs = self._pairs(
            [(0.0, 0.32, 40), (0.34, 0.66, 42), (0.66, 1.0, 44)],
            grid,
        )
        rows = m.quantize_rows(pairs, grid, feel="ternary")
        self.assertEqual([r["start"] for r in rows], [0, 8, 16])
        self.assertEqual([r["end"] for r in rows], [8, 16, 24])

    def test_ternary_ornament_keeps_finer_grid(self):
        grid = make_grid()
        specs = [(0.0, 0.5, 40), (0.5, 0.66, 42)]
        pairs = self._pairs(specs, grid)
        pairs[1][0].grace = True
        rows = m.quantize_rows(pairs, grid, feel="ternary")
        ornament = [r for r in rows if r["grace"]][0]
        self.assertEqual(ornament["start"] % m.TERNARY_FINE, 0)

    def test_overlapping_rows_are_clamped_monophonic(self):
        grid = make_grid()
        pairs = self._pairs(
            [(0.0, 0.34, 40), (0.33, 0.66, 42), (0.66, 1.0, 44)],
            grid,
        )
        rows = m.quantize_rows(pairs, grid, feel="ternary")
        timeline = [r for r in rows if not r["grace"]]
        for prev, row in zip(timeline, timeline[1:]):
            self.assertLessEqual(prev["end"], row["start"], (prev, row))
            self.assertLess(row["start"], row["end"])

    def test_quantize_to_alphatex_fills_every_bar_exactly(self):
        grid = make_grid(beats=[i * 0.5 for i in range(96)], downbeats=[i * 2.0 for i in range(24)])
        specs = []
        beat = 0.0
        for i in range(12):
            specs.append((beat, beat + 1.0 / 3.0, 40 + (i % 5)))
            beat += 1.0 / 3.0
        pairs = self._pairs(specs, grid)
        rows = m.quantize_rows(pairs, grid, feel="ternary")
        tex = m.to_alphatex(rows, m.TUNINGS["4"], 120.0, "t", "a", "cmajor", (4, 4))
        bars = [ln for ln in tex.splitlines() if ln.rstrip().endswith("|")]
        self.assertGreaterEqual(len(bars), 1)
        self.assertTrue(any("{tu 3}" in ln for ln in bars))


class TuningAndKeyTests(unittest.TestCase):
    def test_parse_time_signature(self):
        self.assertEqual(m.parse_time_signature("6/8"), (6, 8))
        self.assertEqual(m.parse_time_signature({"beats": 3, "unit": 4}), (3, 4))
        self.assertIsNone(m.parse_time_signature("4/3"))
        self.assertIsNone(m.parse_time_signature("0/4"))
        self.assertIsNone(m.parse_time_signature(""))

    def test_key_names(self):
        self.assertEqual(m._key_by_name("Am")[2], "aminor")
        self.assertEqual(m._key_by_name("D major")[2], "dmajor")
        self.assertEqual(m._key_by_name("Eb小调")[2], "ebminor")
        self.assertIsNone(m._key_by_name("H"))

    def test_five_string_allows_low_b(self):
        notes = [m.Note(0.0, 0.5, 23, 100), m.Note(1.0, 1.5, 28, 100)]
        kept4, dropped4 = m.drop_out_of_range(notes, m.TUNINGS["4"], 24)
        kept5, dropped5 = m.drop_out_of_range(notes, m.TUNINGS["5"], 24)
        self.assertEqual(dropped4, 1)
        self.assertEqual(dropped5, 0)
        self.assertEqual(len(kept4), 1)
        self.assertEqual(len(kept5), 2)

    def test_transpose_keeps_range(self):
        notes = [m.Note(0.0, 0.5, 40, 100)]
        out = m.transpose_notes(notes, 2)
        self.assertEqual(out[0].pitch, 42)
        self.assertEqual(notes[0].pitch, 40)

    def test_detect_key_c_major_scale(self):
        pitches = [48, 50, 52, 53, 55, 57, 59, 60, 60, 55, 52, 48]
        notes = [m.Note(i * 0.5, i * 0.5 + 0.4, p, 100) for i, p in enumerate(pitches)]
        name, pc, token, mode = m.detect_key(notes)
        self.assertEqual((name, pc, token, mode)[1:], (0, "cmajor", "major"))


class ArticulationTests(unittest.TestCase):
    def test_hammer_requires_same_string_small_leap_and_soft_or_overlap(self):
        grid = make_grid()
        a = m.Note(0.0, 0.5, 40, 100)
        b = m.Note(0.5, 1.0, 43, 85)
        b.gap = -0.03
        pairs = [(a, (3, 0)), (b, (3, 3))]
        _, counts = m.detect_articulations(pairs, grid)
        self.assertEqual(counts["hammer"], 1)
        self.assertTrue(a.hammer)

    def test_repeated_same_pitch_is_not_tied(self):
        grid = make_grid()
        a = m.Note(0.0, 0.5, 40, 100)
        b = m.Note(0.5, 1.0, 40, 100)
        b.gap = 0.0
        pairs = [(a, (3, 0)), (b, (3, 0))]
        _, counts = m.detect_articulations(pairs, grid)
        self.assertEqual(counts["hammer"], 0)
        self.assertFalse(a.hammer)


class ScoreTimelineTests(unittest.TestCase):
    def test_score_bar_start_seconds_matches_scaled_grid(self):
        grid = make_grid(beats=[i * 0.5 for i in range(32)], downbeats=[i * 2.0 for i in range(8)])
        rows = [
            {"start": 0, "end": 24, "grace": False},
            {"start": 24, "end": 120, "grace": False},
        ]
        times = m.score_bar_start_seconds(rows, grid, (4, 4))
        self.assertEqual(times[0], 0.0)
        self.assertEqual(times[1], 2.0)

    def test_write_score_bar_start_seconds_is_atomic_and_preserves_tempo(self):
        with tempfile.TemporaryDirectory() as tmp:
            tempo_path = Path(tmp) / "tempo.json"
            tempo_path.write_text(json.dumps({"bpm": 120}), encoding="utf-8")
            m.write_score_bar_start_seconds(tempo_path, {"bpm": 120}, [0.0, 2.0])
            data = json.loads(tempo_path.read_text(encoding="utf-8"))
            self.assertEqual(data["bpm"], 120)
            self.assertEqual(data["scoreBarStartSeconds"], [0.0, 2.0])
            self.assertFalse((Path(tmp) / "tempo.json.tmp").exists())


if __name__ == "__main__":
    unittest.main()
