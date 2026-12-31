#!/usr/bin/env python3
"""Detect the BPM of an audio file with Beat This! (local, no cloud API).

Usage:
  .venv/bin/python scripts/detect_tempo.py song.mp3 -o tempo.json

The model checkpoint is loaded from, in order:
  1. --checkpoint / XBASS_BEAT_CHECKPOINT (local file path)
  2. the Hugging Face cache (MuScriptor/assets, honoring HF_ENDPOINT)
  3. Beat This!'s official download name ("final0")

The JSON output contains the detected BPM, inferred time signature plus the
beat/downbeat timestamps so later stages can align bars with the original
recording.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import numpy as np

from device_utils import pick_device

BEAT_REPO = "MuScriptor/assets"
BEAT_FILE = "beat_this-final0.ckpt"


def _cached_checkpoint() -> Path | None:
    """Return an already-downloaded checkpoint without touching the network.

    Do not import ``huggingface_hub`` here: its offline flag is read at import
    time, and importing it before the download path would freeze
    ``HF_HUB_OFFLINE=1`` even after we clear it.
    """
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
    # MuScriptor, cached under the project's HF_HOME. Clear the offline flag
    # before the first huggingface_hub import: it is latched at import time.
    endpoint = os.environ.get("HF_ENDPOINT") or "https://hf-mirror.com"
    try:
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


def load_beats(path: Path, checkpoint: str, device: str, max_seconds: float):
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
        beats, downbeats = run(device)
    except Exception as exc:  # noqa: BLE001 - MPS can miss some ops
        if device == "cpu":
            raise
        print(f"detect-tempo: {device} failed ({exc}); retrying on cpu", file=sys.stderr, flush=True)
        beats, downbeats = run("cpu")
    return beats, downbeats, signal, sample_rate


METER_CANDIDATES = (2, 3, 4, 5, 6)


def _onset_envelope(signal, sample_rate: int):
    """Return a beat-agnostic onset-strength curve and its frame duration.

    Uses the energy rise of the low band (bass / kick) plus the full band so
    bar accents are visible even when the recording has little high-frequency
    percussion. Frame hop is ~10 ms.
    """
    from scipy.signal import butter, sosfilt

    x = np.asarray(signal, dtype=np.float32)
    if x.ndim > 1:
        x = x.mean(axis=1) if x.shape[1] <= x.shape[0] else x.mean(axis=0)
    x = x.reshape(-1)
    if x.size == 0 or sample_rate <= 0:
        return None, 0.01
    hop = max(1, int(round(sample_rate * 0.01)))
    win = max(hop * 4, int(round(sample_rate * 0.04)))
    if x.size < win * 2:
        return None, hop / float(sample_rate)

    cutoff = max(40.0, min(220.0, 0.45 * sample_rate))
    try:
        sos = butter(2, cutoff / (sample_rate / 2.0), btype="low", output="sos")
        low = sosfilt(sos, x)
    except Exception:  # noqa: BLE001 - audio features are best-effort
        low = x

    def energy_onset(y):
        sq = y.astype(np.float64) ** 2
        cs = np.concatenate(([0.0], np.cumsum(sq)))
        n = 1 + (len(y) - win) // hop
        starts = np.arange(n) * hop
        rms = np.sqrt(np.maximum((cs[starts + win] - cs[starts]) / win, 0.0))
        return np.maximum(np.diff(rms, prepend=rms[0]), 0.0)

    def normalize(values):
        peak = float(np.percentile(values, 95)) if values.size else 0.0
        if peak <= 1e-9:
            return np.zeros_like(values)
        return np.clip(values / peak, 0.0, 3.0)

    low_on = normalize(energy_onset(low))
    full_on = normalize(energy_onset(x))
    length = min(len(low_on), len(full_on))
    onset = 0.7 * low_on[:length] + 0.3 * full_on[:length]
    return onset, hop / float(sample_rate)


def _sample_onset(onset, frame_dt: float, t: float, before: float = 0.04, after: float = 0.07) -> float:
    if onset is None or frame_dt <= 0 or len(onset) == 0:
        return 0.0
    i0 = max(0, int(round((t - before) / frame_dt)))
    i1 = min(len(onset), int(round((t + after) / frame_dt)) + 1)
    if i1 <= i0:
        return 0.0
    return float(onset[i0:i1].max())


def _match_downbeats(beats: np.ndarray, downbeats: np.ndarray, period: float) -> list[int]:
    tol = max(0.02, 0.08 * period)
    matched: list[int] = []
    for d in downbeats:
        j = int(np.searchsorted(beats, d))
        best_k: int | None = None
        best_err: float | None = None
        for k in (j - 1, j):
            if 0 <= k < len(beats):
                err = abs(float(beats[k]) - float(d))
                if best_err is None or err < best_err:
                    best_err, best_k = err, k
        if best_k is not None and best_err is not None and best_err <= tol:
            if not matched or matched[-1] != best_k:
                matched.append(best_k)
    return matched


def _meter_audio(signal, sample_rate: int | None):
    onset, frame_dt = None, 0.01
    if signal is not None and sample_rate:
        try:
            onset, frame_dt = _onset_envelope(signal, sample_rate)
        except Exception:  # noqa: BLE001 - meter audio evidence is best-effort
            onset, frame_dt = None, 0.01
    return onset, frame_dt


def _beat_autocorr(beats, onset, frame_dt: float, max_lag: int = 8) -> dict[int, float]:
    """Periodicity of beat-level onset accents at bar-length lags."""
    if onset is None or len(beats) < max_lag + 2:
        return {}
    values = np.asarray(
        [_sample_onset(onset, frame_dt, float(t)) for t in beats], dtype=float
    )
    if len(values) < max_lag + 2:
        return {}
    values = values - float(values.mean())
    denom = float(values @ values)
    if denom <= 1e-9:
        return {}
    return {
        lag: float((values[:-lag] @ values[lag:]) / denom)
        for lag in range(1, max_lag + 1)
    }


def _meter_from_slots(
    slots: int, beats, matched, period, bpm, onset, frame_dt: float
):
    """Resolve a detected bars-in-grid-beats length to a printed meter.

    Returns (beats, unit, confidence_multiplier, note).
    """
    if slots == 4:
        return 4, 4, 1.0, "4/4"
    if slots == 3:
        return 3, 4, 1.0, "3/4"
    if slots == 5:
        return 5, 4, 1.0, "5/4"
    if slots not in (2, 6):
        return 4, 4, 1.0, "4/4"

    if onset is not None and len(matched) >= 2:
        ref = matched[0]
        if slots == 6:
            sums = [0.0] * 6
            counts = [0] * 6
            for idx in range(matched[0], matched[-1] + 1):
                pos = (idx - ref) % 6
                sums[pos] += _sample_onset(onset, frame_dt, float(beats[idx]))
                counts[pos] += 1
            profile = [sums[i] / counts[i] if counts[i] else 0.0 for i in range(6)]
            mean = sum(profile) / 6.0
            if mean > 1e-9:
                norm = [v / mean for v in profile]
                strong3 = [norm[0], norm[2], norm[4]]
                weak3 = [norm[1], norm[3], norm[5]]
                c34 = sum(strong3) / 3.0 - sum(weak3) / 3.0
                c68 = (norm[0] + norm[3]) / 2.0 - (norm[1] + norm[2] + norm[4] + norm[5]) / 4.0
                if c68 > c34 + 0.08:
                    return 6, 8, 1.0, "6/8"
                if c34 > c68 + 0.08:
                    return 3, 4, 0.85, "3/4"
            return (6, 8, 0.6, "6/8") if bpm >= 126 else (3, 4, 0.6, "3/4")

        # slots == 2: 6/8 (dotted-quarter tactus) vs 2/4 (quarter tactus).
        if len(beats) >= 2:
            triple_samples: list[float] = []
            half_samples: list[float] = []
            quarter_samples: list[float] = []
            for a, b in zip(beats, beats[1:]):
                span = float(b) - float(a)
                if span <= 0 or span > 3.0 * period or span < 0.4 * period:
                    continue
                for frac in (1.0 / 3.0, 2.0 / 3.0):
                    triple_samples.append(_sample_onset(onset, frame_dt, float(a) + span * frac))
                half_samples.append(_sample_onset(onset, frame_dt, float(a) + span * 0.5))
                for frac in (0.25, 0.75):
                    quarter_samples.append(_sample_onset(onset, frame_dt, float(a) + span * frac))
            if triple_samples and half_samples:
                triple = sum(triple_samples) / len(triple_samples)
                binary = (
                    sum(half_samples) / len(half_samples)
                    + 0.5 * (sum(quarter_samples) / max(1, len(quarter_samples)))
                ) / 1.5
                bias_triple = 1.15 if bpm <= 75 else 1.0
                bias_binary = 1.15 if bpm >= 115 else 1.0
                if triple * bias_triple > binary * bias_binary:
                    return 6, 8, 1.0, "6/8"
                return 2, 4, 1.0, "2/4"
        return (6, 8, 0.6, "6/8") if bpm <= 100 else (2, 4, 0.6, "2/4")
    # No audio signal available: keep the tempo prior.
    if slots == 6:
        return (6, 8, 0.5, "6/8") if bpm >= 126 else (3, 4, 0.5, "3/4")
    return (6, 8, 0.5, "6/8") if bpm <= 100 else (2, 4, 0.5, "2/4")


def infer_meter(beats: np.ndarray, downbeats: np.ndarray, bpm: float, signal=None, sample_rate: int | None = None) -> dict:
    """Infer the printed time signature from Beat This! beats and downbeats.

    The number of Beat This! beats between consecutive downbeats gives the bar
    length in grid slots. That is enough for 4/4, 3/4 and 5/4; 2-slot bars need
    audio evidence to separate 6/8 (triplet subdivision) from 2/4 (duple), and
    6-slot bars need accent grouping to separate 6/8 from 3/4 tracked on eighths.
    Anything uncertain falls back to 4/4.
    """
    default = {
        "timeSignature": "4/4",
        "beats": 4,
        "unit": 4,
        "gridBeatsPerBar": 4,
        "confidence": 0.0,
    }
    if len(beats) < 2 or len(downbeats) < 2:
        return default
    intervals = np.diff(beats)
    intervals = intervals[intervals > 0.05]
    if len(intervals) == 0:
        return default
    period = float(np.median(intervals))
    matched = _match_downbeats(beats, downbeats, period)
    if len(matched) < 2:
        return default

    deltas = [b - a for a, b in zip(matched, matched[1:]) if 0 < b - a <= 32]
    if not deltas:
        return default
    scores: dict[int, float] = {}
    for slots in METER_CANDIDATES:
        total = 0.0
        for d in deltas:
            if d % slots == 0 and d // slots <= 4:
                total += 1.0 / (d // slots)
        scores[slots] = total
    best_slots = max(scores, key=lambda key: (scores[key], key))
    confidence = scores[best_slots] / float(len(deltas))
    onset, frame_dt = _meter_audio(signal, sample_rate)
    autocorr = _beat_autocorr(beats, onset, frame_dt)

    # Mixed or irregular meters (e.g. 5/5+6 songs) make the model's downbeats
    # noisy. A clear 5-beat accent periodicity in the audio is stronger
    # evidence than those inconsistent downbeats.
    if autocorr:
        others = {lag: autocorr.get(lag, -1.0) for lag in range(2, 9) if lag != 5}
        if others:
            second = max(others.values())
            ac5 = autocorr.get(5, -1.0)
            if (
                ac5 >= 0.3
                and ac5 >= second + 0.04
                and all(ac5 >= autocorr.get(lag, -1.0) for lag in range(2, 9))
            ):
                return {
                    "timeSignature": "5/4",
                    "beats": 5,
                    "unit": 4,
                    "gridBeatsPerBar": 5,
                    "confidence": round(max(0.5, min(0.95, confidence)), 3),
                }

    if confidence < 0.45 or scores[best_slots] <= 0.0:
        default["confidence"] = round(max(0.0, min(1.0, confidence)), 3)
        return default

    # 2/4 is often heard by the downbeat model as paired 4/4 bars. Only
    # override a 4/4 vote when downbeats also show a substantial number of
    # 2-beat gaps and the audio accent period is clearly shorter than 4 beats.
    if best_slots == 4 and autocorr:
        count2 = deltas.count(2)
        count4 = deltas.count(4)
        if (
            count2 >= max(3, int(0.2 * len(deltas)))
            and count2 <= count4
            and autocorr.get(2, -1.0) > autocorr.get(4, -1.0) + 0.02
        ):
            return {
                "timeSignature": "2/4",
                "beats": 2,
                "unit": 4,
                "gridBeatsPerBar": 2,
                "confidence": round(max(0.5, confidence * 0.9), 3),
            }

    num, unit, multiplier, _ = _meter_from_slots(
        best_slots, beats, matched, period, bpm, onset, frame_dt
    )
    return {
        "timeSignature": f"{num}/{unit}",
        "beats": num,
        "unit": unit,
        "gridBeatsPerBar": best_slots,
        "confidence": round(max(0.0, min(1.0, confidence * multiplier)), 3),
    }


def _clean_beats(beats: np.ndarray) -> np.ndarray:
    """Drop spurious half-beat entries that make Beat This! report double time.

    Raw (dbn=False) peak picking can put an extra beat between every real beat
    on some songs (e.g. 3/4 ballads). The raw median interval is then the
    half-beat, which doubles the BPM and breaks downbeat-to-beat matching. If a
    substantial share of intervals sits around twice the median, treat that
    longer interval as the real beat and fold the short ones away.
    """
    if len(beats) < 4:
        return beats
    intervals = np.diff(beats)
    valid = intervals[intervals > 0.05]
    if len(valid) < 4:
        return beats
    short = float(np.median(valid))
    longer = valid[(valid >= 1.6 * short) & (valid <= 2.4 * short)]
    shorter_count = len(valid) - len(longer)
    if len(longer) < max(8, int(0.25 * len(valid))):
        return beats
    # A missed beat also shows up as a ~2x interval, but then the long
    # intervals are a minority. Extra half-beats split the beat stream almost
    # in half, so both clusters need comparable weight.
    if len(longer) < 0.6 * max(1, shorter_count):
        return beats
    period = float(np.median(longer))
    if period <= short * 1.4:
        return beats
    min_sep = 0.55 * period
    cleaned: list[float] = []
    for t in beats:
        if cleaned and float(t) - cleaned[-1] < min_sep:
            continue
        cleaned.append(float(t))
    if len(cleaned) < 2:
        return beats
    return np.asarray(cleaned, dtype=float)


def summarize(beats: np.ndarray, downbeats: np.ndarray, signal=None, sample_rate: int | None = None) -> dict:
    if len(beats) < 2:
        raise RuntimeError("Beat This! found fewer than 2 beats; cannot estimate BPM")
    raw_beat_count = int(len(beats))
    beats = _clean_beats(np.asarray(beats, dtype=float))
    intervals = np.diff(beats)
    intervals = intervals[intervals > 0.05]
    if len(intervals) == 0:
        raise RuntimeError("Beat This! returned no usable beat intervals")
    period = float(np.median(intervals))
    bpm = 60.0 / period
    residual = float(np.median(np.abs(intervals - period)))
    meter = infer_meter(beats, downbeats, bpm, signal, sample_rate)
    return {
        "bpm": round(bpm, 3),
        "bpmRounded": int(bpm + 0.5),
        "beatPeriod": round(period, 6),
        "beatCount": int(len(beats)),
        "rawBeatCount": raw_beat_count,
        "downbeatCount": int(len(downbeats)),
        "firstBeat": round(float(beats[0]), 3),
        "firstDownbeat": round(float(downbeats[0]), 3) if len(downbeats) else None,
        "steady": bool(residual <= 0.05 * period),
        "residual": round(residual, 6),
        "timeSignature": meter["timeSignature"],
        "timeSignatureBeats": meter["beats"],
        "timeSignatureUnit": meter["unit"],
        "gridBeatsPerBar": meter["gridBeatsPerBar"],
        "meterConfidence": meter["confidence"],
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
    device = args.device or pick_device()
    print(f"detect-tempo: {audio.name} on {device}; checkpoint={checkpoint}", flush=True)

    beats, downbeats, signal, sample_rate = load_beats(audio, checkpoint, device, args.max_seconds)
    result = summarize(beats, downbeats, signal, sample_rate)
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
        f"detect-tempo: {result['bpm']:.2f} BPM, {result['timeSignature']}, "
        f"{result['beatCount']} beats ({result['rawBeatCount']} raw), "
        f"{result['downbeatCount']} downbeats, "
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
