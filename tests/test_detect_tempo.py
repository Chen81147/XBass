"""Regression tests for scripts/detect_tempo.py (pure NumPy paths only)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import detect_tempo as d  # noqa: E402


class CleanBeatsTests(unittest.TestCase):
    def test_folds_spurious_half_beats(self):
        # Beat This! inserts half-beat entries between some real beats:
        # intervals mix ~short (0.3) and full-beat (0.6) gaps.
        gaps = [0.3, 0.3, 0.6, 0.3, 0.6, 0.3, 0.3, 0.6] * 3
        doubled = np.concatenate([[0.0], np.cumsum(gaps)])
        cleaned = d._clean_beats(doubled)
        self.assertLess(len(cleaned), len(doubled) * 0.75)
        period = float(np.median(np.diff(cleaned)))
        self.assertAlmostEqual(period, 0.6, delta=0.01)
        for gap in np.diff(cleaned):
            self.assertGreater(gap, 0.33)

    def test_keeps_real_beats_untouched(self):
        beats = np.arange(0, 32) * 0.5
        cleaned = d._clean_beats(beats)
        np.testing.assert_allclose(cleaned, beats)

    def test_short_input_is_unchanged(self):
        beats = np.array([0.0, 0.5, 1.0])
        np.testing.assert_allclose(d._clean_beats(beats), beats)


class InferMeterTests(unittest.TestCase):
    def _beats(self, bpm: float, count: int, bar: int):
        period = 60.0 / bpm
        beats = np.arange(count) * period
        downbeats = beats[::bar]
        return beats, downbeats

    def test_four_four(self):
        beats, downbeats = self._beats(120.0, 32, 4)
        meter = d.infer_meter(beats, downbeats, 120.0)
        self.assertEqual(meter["timeSignature"], "4/4")
        self.assertEqual(meter["gridBeatsPerBar"], 4)

    def test_three_four(self):
        beats, downbeats = self._beats(120.0, 30, 3)
        meter = d.infer_meter(beats, downbeats, 120.0)
        self.assertEqual(meter["timeSignature"], "3/4")
        self.assertEqual(meter["gridBeatsPerBar"], 3)

    def test_five_four(self):
        beats, downbeats = self._beats(100.0, 30, 5)
        meter = d.infer_meter(beats, downbeats, 100.0)
        self.assertEqual(meter["timeSignature"], "5/4")
        self.assertEqual(meter["gridBeatsPerBar"], 5)

    def test_insufficient_input_falls_back_to_four_four(self):
        meter = d.infer_meter(np.array([0.0]), np.array([0.0]), 120.0)
        self.assertEqual(meter["timeSignature"], "4/4")
        self.assertEqual(meter["confidence"], 0.0)

    def test_compound_six_slot_without_audio_uses_tempo_prior(self):
        self.assertEqual(d._meter_from_slots(6, [], [], 0.5, 140.0, None, 0.02)[3], "6/8")
        self.assertEqual(d._meter_from_slots(6, [], [], 0.5, 90.0, None, 0.02)[3], "3/4")
        self.assertEqual(d._meter_from_slots(2, [], [], 0.5, 80.0, None, 0.02)[3], "6/8")
        self.assertEqual(d._meter_from_slots(2, [], [], 0.5, 130.0, None, 0.02)[3], "2/4")

    def test_summarize_reports_meter_and_cleans_half_beats(self):
        gaps = [0.3, 0.3, 0.6, 0.3, 0.6, 0.3, 0.3, 0.6] * 3
        doubled = np.concatenate([[0.0], np.cumsum(gaps)])
        real = d._clean_beats(doubled)
        downbeats = real[::4]
        summary = d.summarize(doubled, downbeats)
        self.assertEqual(summary["rawBeatCount"], len(doubled))
        self.assertLess(summary["beatCount"], len(doubled))
        self.assertAlmostEqual(summary["bpm"], 100.0, delta=0.5)
        self.assertEqual(summary["timeSignature"], "4/4")
        self.assertEqual(summary["gridBeatsPerBar"], 4)


if __name__ == "__main__":
    unittest.main()
