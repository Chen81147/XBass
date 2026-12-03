"""XBass local API (POC).

The transcription engine is intentionally called as a subprocess
(`uvx muscriptor ...`) instead of being imported, so the heavy model
dependencies stay isolated from this API process.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI

app = FastAPI(title="XBass API", version="0.1.0")

ROOT = Path(__file__).resolve().parents[2]
DATA_INPUT = ROOT / "data" / "input"
DATA_OUTPUT = ROOT / "data" / "output"


@app.get("/api/health")
def health() -> dict:
    return {
        "ok": True,
        "service": "xbass",
        "input_dir": str(DATA_INPUT),
        "output_dir": str(DATA_OUTPUT),
    }


@app.get("/api/instruments")
def instruments() -> dict:
    # Keep in sync with MuScriptor's MT3_FULL_PLUS groups.
    return {
        "bass": ["electric_bass", "acoustic_bass"],
        "guitar": ["acoustic_guitar", "clean_electric_guitar", "distorted_electric_guitar"],
    }