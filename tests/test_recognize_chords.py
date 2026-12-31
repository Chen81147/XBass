"""Regression tests for scripts/recognize_chords.py (NumPy-only paths)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import recognize_chords as rc  # noqa: E402


def chroma(pitches: dict[int, float]) -> np.ndarray:
    vec = np.zeros(12, dtype=np.float64)
    for pc, weight in pitches.items():
        vec[pc % 12] += weight
    return vec


def bass(pc: int) -> np.ndarray:
    vec = np.zeros(12, dtype=np.float64)
    vec[pc % 12] = 1.0
    return vec


class TemplateTests(unittest.TestCase):
    def test_templates_cover_all_roots_and_are_normalized(self):
        roots = {root for root, _, _, _ in rc.TEMPLATES}
        self.assertEqual(roots, set(range(12)))
        self.assertGreaterEqual(len(rc.TEMPLATES), 12 * len(rc.QUALITY_TONES))
        for _, _, tmpl, _ in rc.TEMPLATES:
            self.assertAlmostEqual(float(np.linalg.norm(tmpl)), 1.0, places=6)


class ScoreChordTests(unittest.TestCase):
    def test_recognizes_c_major_triad(self):
        seg = chroma({0: 1.0, 4: 0.9, 7: 0.8})
        key_pcs = rc._key_pcs(0, "major")
        ranked = rc._score_chord(seg, bass(0), key_pcs, 0)
        self.assertEqual((ranked[0][1], ranked[0][2]), (0, ""))

    def test_recognizes_a_minor_triad(self):
        seg = chroma({9: 1.0, 0: 0.9, 4: 0.8})
        key_pcs = rc._key_pcs(9, "minor")
        ranked = rc._score_chord(seg, bass(9), key_pcs, 9)
        self.assertEqual((ranked[0][1], ranked[0][2]), (9, "m"))

    def test_recognizes_dominant_seventh(self):
        seg = chroma({7: 1.0, 11: 0.9, 2: 0.85, 5: 0.8})
        key_pcs = rc._key_pcs(0, "major")
        ranked = rc._score_chord(seg, bass(7), key_pcs, 0)
        self.assertEqual((ranked[0][1], ranked[0][2]), (7, "7"))

    def test_bass_prior_breaks_tie_between_relative_chords(self):
        # C6 and Am7 share the same pitch-class set; the bass note decides.
        seg = chroma({0: 0.8, 4: 1.0, 7: 0.8, 9: 1.0})
        key_pcs = rc._key_pcs(0, "major")
        c_bass = rc._score_chord(seg, bass(0), key_pcs, 0)[0]
        a_bass = rc._score_chord(seg, bass(9), key_pcs, 0)[0]
        self.assertEqual((c_bass[1], c_bass[2]), (0, "6"))
        self.assertEqual((a_bass[1], a_bass[2]), (9, "m7"))

    def test_silent_segment_falls_back_deterministically(self):
        ranked = rc._score_chord(np.zeros(12), np.zeros(12), rc._key_pcs(0, "major"), 0)
        self.assertEqual(ranked[0], (0.0, 0, ""))

    def test_best_segment_reports_confidence(self):
        seg = chroma({0: 1.0, 4: 0.9, 7: 0.8})
        score, root, quality, confidence = rc._best_segment(
            seg, bass(0), rc._key_pcs(0, "major"), 0
        )
        self.assertEqual((root, quality), (0, ""))
        self.assertGreater(score, 0.5)
        self.assertGreaterEqual(confidence, 0.0)
        self.assertLessEqual(confidence, 1.0)


class KeyTests(unittest.TestCase):
    def test_key_pcs(self):
        self.assertEqual(rc._key_pcs(0, "major"), {0, 2, 4, 5, 7, 9, 11})
        # Minor scale profile carries both the natural and raised 7th.
        self.assertEqual(rc._key_pcs(9, "minor"), {9, 11, 0, 2, 4, 5, 7, 8})

    def test_detect_key_from_c_major_profile(self):
        profile = np.array(rc.MAJOR_PROFILE, dtype=np.float64)
        name, mode, pc = rc._detect_key(profile)
        self.assertEqual((name, mode, pc), ("C", "major", 0))

    def test_detect_key_empty_chroma_defaults_to_c_major(self):
        self.assertEqual(rc._detect_key(np.zeros(12)), ("C", "major", 0))


if __name__ == "__main__":
    unittest.main()
