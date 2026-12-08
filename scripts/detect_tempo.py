#!/usr/bin/env python3
"""Detect the BPM of an audio file with Beat This! (local, no cloud API).

Usage:
  .venv/bin/python scripts/detect_tempo.py song.mp3 -o tempo.json

The model checkpoint is loaded from, in order:
  1. --checkpoint / XBASS_BEAT_CHECKPOINT (local path or URL)
  2. the Hugging Face cache (MuScriptor/assets, honoring HF_ENDPOINT)
  3. Beat This!'s official download name ("final0")

The JSON output contains the detected BPM plus the beat/downbeat timestamps so
later stages can align bars with the original recording.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import numpy as np

BEAT_REPO = "MuScriptor/assets"
BEAT_FILE = "beat_this-final0.ckpt"


def _cached_checkpoint() -> Path | None:
    """Return an already-downloaded checkpoint without touching the network.

    Older builds called ``hf_hub_download`` on every job, which still performed
    a Hub request even when the file was cached. Resolve the cache first so the
    pipeline never depends on the network (or Hugging Face's egress quota) once
    the checkpoint is on disk.
    """
    try:
        from huggingface_hub import try_to_load_from_cache

        cached = try_to_load_from_cache(BEAT_REPO, BEAT_FILE)
        if isinstance(cached, str):
            path = Path(cached)
            if path.is_file():
                return path
    except Exception:  # noqa: BLE001 - fall back to a manual cache scan
        pass

    roots: list[Path] = []
    hf_home = os.environ.get("HF_HOME")
    roots.append(
        Path(hf_home).expanduser()
        if hf_home
        else Path.home() / ".cache" / "huggingface"
    )
    # The dev/CLI pipeline keeps its cache inside the repo even when HF_HOME is
    # not exported; check it as a fallback for manual runs.
    roots.append(Path(__file__).resolve().parents[1] / ".cache" / "huggingface")
    for root in roots:
        snapshots = root / "hub" / "models--MuScriptor--assets" / "snapshots"
        if not snapshots.is_dir():
            continue
        for path in sorted(snapshots.glob(f"*/{BEAT_FILE}"), reverse=True):
            if path.is_file():
                return path
    return None


def resolve_checkpoint(explicit: str | None) -> str:
    """Return a local checkpoint path, downloading once if necessary."""
    candidates = [
        explicit,
        os.environ.get("XBASS_BEAT_CHECKPOINT"),
        str(Path.home() / ".cache" / "torch" / "hub" / "checkpoints" / "beat_this-final0.ckpt"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).expanduser().is_file():
            return str(Path(candidate).expanduser())

    cached = _cached_checkpoint()
    if cached is not None:
        return str(cached)

    # Only missing checkpoints hit the network. The official JKU host can be
    # very slow from some networks, so prefer the mirrored checkpoint used by
    # MuScriptor, cached under the project's HF_HOME.
    endpoint = os.environ.get("HF_ENDPOINT") or "https://hf-mirror.com"
    try:
        # _worker_env may set HF_HUB_OFFLINE once the Dettato weights are cached;
        # clear it before importing the Hub so this one-time download can run.
        os.environ.pop("HF_HUB_OFFLINE", None)
        from huggingface_hub import hf_hub_download

        print(f"detect-tempo: fetching {BEAT_REPO}/{BEAT_FILE} via {endpoint}", flush=True)
        return hf_hub_download(
            repo_id=BEAT_REPO,
            filename=BEAT_FILE,
            endpoint=endpoint,
        )
    except Exception as exc:  # noqa: BLE001 - fall back to the official loader
        print(f"detect-tempo: mirrored checkpoint unavailable ({exc})", file=sys.stderr, flush=True)

    # Let beat_this try its own official checkpoint location.
    return "final0"


def load_beats(path: Path, checkpoint: str, device: str, max_seconds: float) -> tuple[np.ndarray, np.ndarray]:
    from beat_this.inference import Audio2Beats
    from beat_this.preprocessing import load_audio

    signal, sample_rate = load_audio(str(path))
    if max_seconds > 0:
        samples = int(max_seconds * sample_rate)
        if len(signal) > samples:
            signal = signal[:samples]

    def run(target: str):
        model = Audio2Beats(checkpoint_path=checkpoint, device=target, dbn=False)
        beats, downbeats = model(signal, sample_rate)
        return (
            np.asarray(beats, dtype=float).reshape(-1),
            np.asarray(downbeats, dtype=float).reshape(-1),
        )

    try:
        return run(device)
    except Exception as exc:  # noqa: BLE001 - MPS can miss some ops
        if device == "cpu":
            raise
        print(f"detect-tempo: {device} failed ({exc}); retrying on cpu", file=sys.stderr, flush=True)
        return run("cpu")


def summarize(beats: np.ndarray, downbeats: np.ndarray) -> dict:
    if len(beats) < 2:
        raise RuntimeError("Beat This! found fewer than 2 beats; cannot estimate BPM")
    intervals = np.diff(beats)
    intervals = intervals[intervals > 0.05]
    if len(intervals) == 0:
        raise RuntimeError("Beat This! returned no usable beat intervals")
    period = float(np.median(intervals))
    bpm = 60.0 / period
    residual = float(np.median(np.abs(intervals - period)))
    return {
        "bpm": round(bpm, 3),
        "bpmRounded": int(round(bpm)),
        "beatPeriod": round(period, 6),
        "beatCount": int(len(beats)),
        "downbeatCount": int(len(downbeats)),
        "firstBeat": round(float(beats[0]), 3),
        "firstDownbeat": round(float(downbeats[0]), 3) if len(downbeats) else None,
        "steady": bool(residual <= 0.05 * period),
        "residual": round(residual, 6),
        "beats": [round(float(x), 4) for x in beats],
        "downbeats": [round(float(x), 4) for x in downbeats],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Beat This! BPM detection")
    parser.add_argument("audio", type=Path)
    parser.add_argument("-o", "--output", type=Path, required=True)
    parser.add_argument("--device", default=None)
    parser.add_argument("--checkpoint", default=None)
    parser.add_argument(
        "--max-seconds",
        type=float,
        default=float(os.environ.get("XBASS_BEAT_MAX_SECONDS") or 0.0),
        help="analyze only the first N seconds (0 = whole track)",
    )
    args = parser.parse_args()

    audio = args.audio.expanduser().resolve()
    if not audio.is_file():
        raise SystemExit(f"audio not found: {audio}")

    started = time.time()
    checkpoint = resolve_checkpoint(args.checkpoint)
    device = args.device or os.environ.get("XBASS_DEVICE")
    if not device:
        try:
            import torch

            device = "mps" if torch.backends.mps.is_available() else "cpu"
        except Exception:  # noqa: BLE001
            device = "cpu"
    print(f"detect-tempo: {audio.name} on {device}; checkpoint={checkpoint}", flush=True)

    beats, downbeats = load_beats(audio, checkpoint, device, args.max_seconds)
    result = summarize(beats, downbeats)
    result.update(
        {
            "source": "beat_this",
            "audio": str(audio),
            "device": device,
            "elapsed": round(time.time() - started, 2),
        }
    )

    args.output.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.output.with_name(args.output.name + ".tmp")
    tmp.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, args.output)
    print(
        f"detect-tempo: {result['bpm']:.2f} BPM, "
        f"{result['beatCount']} beats, {result['downbeatCount']} downbeats, "
        f"{result['elapsed']:.2f}s",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001 - worker boundary
        import traceback

        traceback.print_exc()
        print(f"detect-tempo: ERROR {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        raise SystemExit(1)
