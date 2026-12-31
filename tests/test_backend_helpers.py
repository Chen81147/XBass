"""Backend helper tests. Run with app/backend/.venv (has FastAPI installed):

    app/backend/.venv/bin/python -m unittest tests.test_backend_helpers -v
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "app" / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

HAS_FASTAPI = importlib.util.find_spec("fastapi") is not None
if HAS_FASTAPI:
    import main as backend  # type: ignore  # noqa: E402


@unittest.skipUnless(HAS_FASTAPI, "FastAPI is only installed in app/backend/.venv")
class BackendHelperTests(unittest.TestCase):
    def test_valid_bar_start_seconds_accepts_finite_numbers(self):
        self.assertEqual(backend._valid_bar_start_seconds([0, 1.5, 2]), [0.0, 1.5, 2.0])

    def test_valid_bar_start_seconds_rejects_invalid(self):
        for value in (None, [], "x", [1.0, float("nan")], [True], ["1"]):
            self.assertIsNone(backend._valid_bar_start_seconds(value), value)

    def test_clean_export_base(self):
        self.assertEqual(backend._clean_export_base("  歌名/版本?  "), "歌名_版本_")
        self.assertEqual(backend._clean_export_base(""), "")
        self.assertEqual(backend._clean_export_base("CON"), "_CON")

    def test_project_slug(self):
        slug = backend._project_slug("Stevie Wonder - Isn't She Lovely.mp3")
        self.assertEqual(slug, "Stevie Wonder - Isn't She Lovely.mp3")
        self.assertEqual(backend._project_slug("a/b:c.mp3"), "b_c.mp3")
        self.assertEqual(backend._project_slug(""), "audio.wav")


if __name__ == "__main__":
    unittest.main()
