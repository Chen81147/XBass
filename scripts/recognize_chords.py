#!/usr/bin/env python3
"""Recognize one or two chords per score bar from a project's stems.

The bass line alone rarely tells a major chord from a minor one, so the
detector listens to the non-drum harmonic mix (other + vocals + bass).  Each
score bar is aligned to real audio seconds through ``tempo.json``'s
``scoreBarStartSeconds`` (the same mapping the stem waveform uses).

Results are cached in ``chords.json`` next to ``job.json``:

    {
      "version": 1,
      "sourceKey": "B",
      "sourceKeyMode": "major",
      "source": "stems",
      "bars": [
        {
          "index": 0,
          "start": 1.88,
          "end": 3.9,
          "chords": [
            {"pc": 11, "quality": "7", "startBeat": 0, "startRatio": 0.0,
             "confidence": 0.72},
            ...
          ]
        }
      ]
    }

Chord roots are stored as absolute pitch classes (concert pitch, i.e. the
original audio key).  The frontend converts them to names/scale degrees in
the score's current key and can re-render when the user transposes.

This script only needs numpy/scipy/soundfile from the root .venv.  It never
uploads audio.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

HARMONIC_SR = 22050
BASS_SR = 11025
# MIDI note ranges for chroma folding: chords/vocals sit above the bass
# register; the bass stem is analysed separately for root priors.
HARMONIC_MIDI_MIN = 48
HARMONIC_MIDI_MAX = 88
BASS_MIDI_MIN = 25
BASS_MIDI_MAX = 60

# Chord vocabulary.  Values are tonal weights by interval from the root;
# templates are normalized so a louder bar does not beat a cleaner one.
QUALITY_TONES: dict[str, dict[int, float]] = {
    "": {0: 1.25, 4: 1.0, 7: 0.95},
    "m": {0: 1.25, 3: 1.0, 7: 0.95},
    "5": {0: 1.25, 7: 1.0},
    "dim": {0: 1.15, 3: 0.95, 6: 0.95},
    "aug": {0: 1.15, 4: 0.95, 8: 0.95},
    "sus2": {0: 1.15, 2: 0.95, 7: 0.95},
    "sus4": {0: 1.15, 5: 0.95, 7: 0.95},
    "7": {0: 1.25, 4: 1.0, 7: 0.85, 10: 0.78},
    "maj7": {0: 1.25, 4: 1.0, 7: 0.85, 11: 0.78},
    "m7": {0: 1.25, 3: 1.0, 7: 0.85, 10: 0.78},
    "m7b5": {0: 1.15, 3: 0.95, 6: 0.9, 10: 0.75},
    "dim7": {0: 1.15, 3: 0.95, 6: 0.85, 9: 0.8},
    "6": {0: 1.15, 4: 0.95, 7: 0.85, 9: 0.65},
    "m6": {0: 1.15, 3: 0.95, 7: 0.85, 9: 0.65},
}

# Extra penalty for richer chords: sevenths/extensions need clear evidence
# before they beat the plain triad.
QUALITY_PENALTY: dict[str, float] = {
    "5": 0.018,
    "": 0.0,
    "m": 0.0,
    "dim": 0.012,
    "aug": 0.02,
    "sus2": 0.02,
    "sus4": 0.018,
    "6": 0.028,
    "m6": 0.03,
    "7": 0.016,
    "maj7": 0.018,
    "m7": 0.016,
    "m7b5": 0.035,
    "dim7": 0.04,
}

MAJOR_PROFILE = np.array(
    [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
)
MINOR_PROFILE = np.array(
    [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]
)

# Semitone offsets that belong to the key (natural minor plus the raised 7th
# commonly borrowed for the dominant in minor).
MAJOR_SCALE = {0, 2, 4, 5, 7, 9, 11}
MINOR_SCALE = {0, 2, 3, 5, 7, 8, 10, 11}

BEAT_SPLIT_PENALTY = 0.022
MIN_SEGMENT_BEATS = 0.75


def _resample_mono(path: Path, target_sr: int) -> tuple[np.ndarray, int] | None:
    try:
        audio, sr = sf.read(path, always_2d=True, dtype="float32")
    except Exception:  # noqa: BLE001 - missing/corrupt stem is non-fatal
        return None
    if audio.size == 0 or sr <= 0:
        return None
    mono = audio.mean(axis=1)
    if sr != target_sr:
        g = math.gcd(sr, target_sr)
        mono = resample_poly(mono, target_sr // g, sr // g).astype(np.float32)
    return mono, target_sr


def _mix_stems(project: Path) -> tuple[np.ndarray | None, np.ndarray | None, str]:
    """Return (harmonic mix @22050, bass track @11025, source tag)."""
    stems = project / "stems"
    other = _resample_mono(stems / "other.mp3", HARMONIC_SR)
    vocals = _resample_mono(stems / "vocals.mp3", HARMONIC_SR)
    bass = _resample_mono(stems / "bass.wav", HARMONIC_SR)
    harmonic_parts: list[tuple[np.ndarray, float]] = []
    # Keep the stems' natural relative levels: RMS-normalizing each stem would
    # boost a near-silent "other" track into a wall of noise on sparse intros.
    if other is not None:
        harmonic_parts.append((other[0], 1.0))
    if vocals is not None:
        harmonic_parts.append((vocals[0], 0.45))
    if bass is not None:
        harmonic_parts.append((bass[0], 0.45))

    bass_low = _resample_mono(stems / "bass.wav", BASS_SR)
    bass_signal = bass_low[0] if bass_low is not None else None

    if not harmonic_parts:
        if bass_signal is not None:
            return None, bass_signal, "bass"
        return None, None, "none"
    length = max(len(part) for part, _ in harmonic_parts)
    mix = np.zeros(length, dtype=np.float32)
    for part, weight in harmonic_parts:
        mix[: len(part)] += part * weight
    total_w = sum(w for _, w in harmonic_parts)
    if total_w > 0:
        mix /= total_w
    return mix, bass_signal, "stems"


def _chroma_frames(
    signal: np.ndarray,
    sr: int,
    n_fft: int,
    hop: int,
    midi_min: int,
    midi_max: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Return (chroma[frames,12], frame_centers_seconds).

    Folds the FFT onto a log-frequency semitone grid first (so every semitone
    contributes equally), then sums notes into the 12 pitch classes.
    """
    if signal is None or len(signal) == 0:
        return np.zeros((0, 12), dtype=np.float64), np.zeros(0, dtype=np.float64)
    window = np.hanning(n_fft).astype(np.float32)
    if len(signal) >= n_fft:
        n_frames = 1 + (len(signal) - n_fft) // hop
    else:
        n_frames = 1
    if n_frames <= 0:
        return np.zeros((0, 12), dtype=np.float64), np.zeros(0, dtype=np.float64)
    centers = (np.arange(n_frames, dtype=np.float64) * hop + n_fft / 2) / sr

    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
    notes = np.arange(midi_min, midi_max + 1)
    # Five sub-semitone probes per note approximate a narrow band around the
    # note fundamental / partial cluster.
    offsets = np.linspace(-0.38, 0.38, 5)
    probe_midi = notes[:, None] + offsets[None, :]
    probe_freqs = 440.0 * np.power(2.0, (probe_midi - 69.0) / 12.0)
    note_pcs = np.mod(notes, 12)
    valid_notes = (probe_freqs[:, 0] >= freqs[1]) & (probe_freqs[:, -1] <= freqs[-1])
    notes = notes[valid_notes]
    probe_freqs = probe_freqs[valid_notes]
    note_pcs = note_pcs[valid_notes]
    if len(notes) == 0:
        return np.zeros((n_frames, 12), dtype=np.float64), centers

    out = np.zeros((n_frames, 12), dtype=np.float64)
    padded = np.pad(signal, (0, max(0, (n_frames - 1) * hop + n_fft - len(signal))))
    block = 256
    for start in range(0, n_frames, block):
        end = min(n_frames, start + block)
        offsets_samples = np.arange(start, end) * hop
        index = offsets_samples[:, None] + np.arange(n_fft)[None, :]
        chunk = padded[index] * window[None, :]
        spec = np.abs(np.fft.rfft(chunk, axis=1))
        # Keep linear magnitudes: power/log compression flattens the spectrum
        # into near-equal pitch classes and loses the chord's clear peaks.
        note_energy = _interp_notes(spec, freqs, probe_freqs)
        chroma = np.zeros((end - start, 12), dtype=np.float64)
        for pc in range(12):
            mask = note_pcs == pc
            if np.any(mask):
                chroma[:, pc] = note_energy[:, mask].sum(axis=1)
        out[start:end] = chroma
    return out, centers


def _interp_notes(
    spec: np.ndarray, freqs: np.ndarray, probe_freqs: np.ndarray
) -> np.ndarray:
    """Interpolate one spectrum block at fractional frequency probes."""
    pos = np.interp(probe_freqs.ravel(), freqs, np.arange(len(freqs)))
    pos = pos.reshape(probe_freqs.shape)
    lo = np.floor(pos).astype(int)
    hi = np.minimum(lo + 1, len(freqs) - 1)
    lo = np.clip(lo, 0, len(freqs) - 1)
    frac = pos - np.floor(pos)
    # spec: [frames, bins], pos: [notes, probes]
    vals = spec[:, lo] * (1.0 - frac)[None, :, :] + spec[:, hi] * frac[None, :, :]
    return vals.mean(axis=2)


def _segment_chroma(
    chroma: np.ndarray,
    times: np.ndarray,
    t0: float,
    t1: float,
) -> np.ndarray:
    if len(times) == 0:
        return np.zeros(12, dtype=np.float64)
    mask = (times >= t0) & (times < t1)
    if not np.any(mask):
        # Pick the closest frame at the midpoint instead of returning silence.
        mid = (t0 + t1) * 0.5
        i = int(np.argmin(np.abs(times - mid)))
        vec = chroma[i]
    else:
        vec = chroma[mask].mean(axis=0)
    vec = np.maximum(vec, 0.0)
    total = float(vec.sum())
    if total <= 1e-12:
        return np.zeros(12, dtype=np.float64)
    return np.sqrt(vec / total)


def _detect_key(global_chroma: np.ndarray) -> tuple[str, str, int]:
    """K-S key guess fallback for old projects without key metadata."""
    names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
    if global_chroma.sum() <= 1e-12:
        return "C", "major", 0
    best: tuple[float, int, str] | None = None
    for tonic in range(12):
        shifted = np.roll(global_chroma, -tonic)
        for mode, profile in (("major", MAJOR_PROFILE), ("minor", MINOR_PROFILE)):
            if shifted.std() < 1e-12:
                corr = 0.0
            else:
                corr = float(np.corrcoef(shifted, profile)[0, 1])
            if best is None or corr > best[0]:
                best = (corr, tonic, mode)
    assert best is not None
    return names[best[1]], best[2], best[1]


def _key_pcs(tonic_pc: int, mode: str) -> set[int]:
    scale = MINOR_SCALE if mode == "minor" else MAJOR_SCALE
    return {(tonic_pc + step) % 12 for step in scale}


def _templates() -> list[tuple[int, str, np.ndarray, np.ndarray]]:
    """Precompute normalized templates for every root/quality."""
    result: list[tuple[int, str, np.ndarray, np.ndarray]] = []
    for root in range(12):
        for quality, tones in QUALITY_TONES.items():
            vec = np.zeros(12, dtype=np.float64)
            for interval, weight in tones.items():
                vec[(root + interval) % 12] = weight
            norm = float(np.linalg.norm(vec))
            if norm <= 0:
                continue
            result.append((root, quality, vec / norm, np.array(list(tones))))
    return result


TEMPLATES = _templates()


def _score_chord(
    seg: np.ndarray,
    bass_vec: np.ndarray,
    key_pcs: set[int],
    tonic_pc: int,
) -> list[tuple[float, int, str]]:
    """Return (score, root_pc, quality) for all candidates, best first."""
    if seg.sum() <= 1e-9:
        # Silent/empty segment: still provide a deterministic fallback.
        return [(0.0, tonic_pc, "")] + [
            (0.0, root, quality) for root, quality, _, _ in TEMPLATES[1:]
        ]
    seg_norm = float(np.linalg.norm(seg))
    if seg_norm <= 0:
        return [(0.0, tonic_pc, "")]
    x = seg / seg_norm
    bass = bass_vec / float(bass_vec.sum()) if bass_vec.sum() > 1e-9 else None
    scored: list[tuple[float, int, str]] = []
    for root, quality, tmpl, intervals in TEMPLATES:
        cosine = float(np.dot(x, tmpl))
        score = cosine
        # Bass root prior: the bass most often plays the chord root.  Keep it
        # modest so inversions can still be labelled by their actual root.
        if bass is not None:
            score += 0.13 * float(bass[root])
        # Key prior resolves weak thirds/relative major-minor ambiguity.
        pcs = {(root + int(i)) % 12 for i in intervals}
        if pcs.issubset(key_pcs):
            score += 0.035
        score -= QUALITY_PENALTY.get(quality, 0.0)
        scored.append((score, root, quality))
    scored.sort(key=lambda item: item[0], reverse=True)
    return scored


def _best_segment(
    seg: np.ndarray,
    bass: np.ndarray,
    key_pcs: set[int],
    tonic_pc: int,
) -> tuple[float, int, str, float]:
    ranked = _score_chord(seg, bass, key_pcs, tonic_pc)
    best_score, root, quality = ranked[0]
    second = ranked[1][0] if len(ranked) > 1 else best_score - 0.01
    confidence = float(max(0.0, min(1.0, best_score - 0.5 * (best_score - second))))
    return float(best_score), root, quality, confidence


def _load_meta(project: Path) -> dict[str, Any]:
    job: dict[str, Any] = {}
    try:
        job = json.loads((project / "job.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return job


def _bar_data(project: Path, tempo: dict[str, Any], audio_duration: float) -> tuple[list[float], float, int]:
    starts_raw = tempo.get("scoreBarStartSeconds")
    bpm = float(tempo.get("bpm") or 120.0)
    ts_beats = int(tempo.get("timeSignatureBeats") or 4)
    ts_unit = int(tempo.get("timeSignatureUnit") or 4)
    beat_period = float(tempo.get("beatPeriod") or (60.0 / max(bpm, 1.0)))
    bar_duration = beat_period * ts_beats * (4.0 / max(ts_unit, 1))
    # For 4/4 beatPeriod=0.5 => bar=2s. For 6/8 Beat This's beatPeriod
    # describes its beat grid; deriving bar length from scoreBarStartSeconds
    # is more reliable when available.
    starts: list[float] = []
    if isinstance(starts_raw, list) and starts_raw:
        for item in starts_raw:
            try:
                value = float(item)
            except (TypeError, ValueError):
                continue
            if math.isfinite(value):
                starts.append(value)
    if len(starts) >= 2:
        diffs = np.diff(starts)
        bar_duration = float(np.median(diffs[diffs > 0.05])) if np.any(diffs > 0.05) else bar_duration
    elif not starts:
        first = tempo.get("firstDownbeat") or tempo.get("firstBeat") or 0.0
        start = float(first)
        if start < 0:
            start = 0.0
        while start < max(audio_duration, start + bar_duration):
            starts.append(start)
            start += bar_duration
            if len(starts) > 10000:
                break
    if not starts:
        starts = [0.0]
    return starts, bar_duration, max(1, ts_beats)


def _beats_per_bar(tempo: dict[str, Any], bar_duration: float) -> int:
    ts_beats = tempo.get("timeSignatureBeats")
    if isinstance(ts_beats, int) and 1 <= ts_beats <= 16:
        return ts_beats
    bpm = float(tempo.get("bpm") or 120.0)
    beat_period = float(tempo.get("beatPeriod") or (60.0 / max(bpm, 1.0)))
    if beat_period > 0.05:
        estimate = int(round(bar_duration / beat_period))
        if 1 <= estimate <= 16:
            return estimate
    return 4


def recognize(project: Path) -> dict[str, Any]:
    job = _load_meta(project)
    tempo: dict[str, Any] = {}
    try:
        tempo = json.loads((project / "tempo.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        tempo = {}

    mix, bass_signal, source = _mix_stems(project)
    if mix is None and bass_signal is None:
        return {
            "version": 1,
            "sourceKey": None,
            "sourceKeyMode": None,
            "source": "none",
            "bars": [],
        }

    # Harmonic chroma (middle register) and low bass chroma for root priors.
    if mix is not None:
        chroma, times = _chroma_frames(
            mix,
            HARMONIC_SR,
            n_fft=4096,
            hop=1024,
            midi_min=HARMONIC_MIDI_MIN,
            midi_max=HARMONIC_MIDI_MAX,
        )
        duration = len(mix) / HARMONIC_SR
    else:
        chroma = np.zeros((0, 12), dtype=np.float64)
        times = np.zeros(0, dtype=np.float64)
        duration = len(bass_signal) / BASS_SR if bass_signal is not None else 0.0
    if bass_signal is not None:
        bass_chroma, bass_times = _chroma_frames(
            bass_signal,
            BASS_SR,
            n_fft=8192,
            hop=2048,
            midi_min=BASS_MIDI_MIN,
            midi_max=BASS_MIDI_MAX,
        )
        duration = max(duration, len(bass_signal) / BASS_SR)
    else:
        bass_chroma = np.zeros((0, 12), dtype=np.float64)
        bass_times = np.zeros(0, dtype=np.float64)

    # If there is no harmonic mix, use bass chroma as the harmonic source too.
    if mix is None and len(bass_chroma):
        chroma, times = bass_chroma, bass_times

    starts, bar_duration, _ = _bar_data(project, tempo, duration)
    n_beats = _beats_per_bar(tempo, bar_duration)

    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    source_key = result.get("sourceKey") or result.get("key") or job.get("key")
    source_mode = (
        result.get("sourceKeyMode")
        or result.get("keyMode")
        or job.get("keyMode")
    )
    if not source_key or not isinstance(source_key, str):
        global_chroma = chroma.mean(axis=0) if len(chroma) else np.zeros(12)
        source_key, source_mode, tonic_pc = _detect_key(global_chroma)
    else:
        # Parse display key root such as "F#", "Bb", "Am".
        raw = source_key.strip()
        minor = raw.endswith("m")
        root = raw[:-1] if minor else raw
        names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
        flats = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
        root = root.replace("♯", "#").replace("♭", "b")
        if root in names:
            tonic_pc = names.index(root)
        elif root in flats:
            tonic_pc = flats.index(root)
        else:
            tonic_pc = 0
        source_mode = source_mode if source_mode in ("major", "minor") else (
            "minor" if minor else "major"
        )
    if source_mode not in ("major", "minor"):
        source_mode = "minor" if str(source_key).endswith("m") else "major"
    key_pcs = _key_pcs(tonic_pc, source_mode)

    bars: list[dict[str, Any]] = []
    total_bars = len(starts)
    for index in range(total_bars):
        t0 = float(starts[index])
        t1 = float(starts[index + 1]) if index + 1 < total_bars else t0 + bar_duration
        if t1 <= t0:
            t1 = t0 + bar_duration
        # Clamp the analysis window to the actual audio, but keep the score
        # timing intact in the output.
        a0 = min(max(t0, 0.0), max(duration, 0.0))
        a1 = min(max(t1, 0.0), max(duration, 0.0))
        if a1 - a0 < 0.05:
            # Empty/silent lead bar: carry the previous chord if possible.
            if bars and bars[-1]["chords"]:
                prev = bars[-1]["chords"][-1]
                chord = {
                    "pc": prev["pc"],
                    "quality": prev["quality"],
                    "startBeat": 0,
                    "startRatio": 0.0,
                    "confidence": 0.0,
                }
                bars.append(
                    {"index": index, "start": t0, "end": t1, "chords": [chord]}
                )
            else:
                bars.append({"index": index, "start": t0, "end": t1, "chords": []})
            continue

        seg_all = _segment_chroma(chroma, times, a0, a1)
        bass_all = _segment_chroma(bass_chroma, bass_times, a0, a1)
        if float(seg_all.sum()) <= 1e-9:
            if bars and bars[-1]["chords"]:
                prev = bars[-1]["chords"][-1]
                chords = [
                    {
                        "pc": prev["pc"],
                        "quality": prev["quality"],
                        "startBeat": 0,
                        "startRatio": 0.0,
                        "confidence": 0.0,
                    }
                ]
            else:
                chords = []
            bars.append({"index": index, "start": t0, "end": t1, "chords": chords})
            continue

        best1_score, best1_root, best1_quality, best1_conf = _best_segment(
            seg_all, bass_all, key_pcs, tonic_pc
        )
        best_chords = [
            {
                "pc": int(best1_root),
                "quality": best1_quality,
                "startBeat": 0,
                "startRatio": 0.0,
                "confidence": round(best1_conf, 4),
            }
        ]
        best_total = best1_score

        # Try two-chord splits on interior score beats.  Beat positions are
        # linear inside the bar, matching how the score itself is laid out.
        min_span = max(0.18, (bar_duration / n_beats) * MIN_SEGMENT_BEATS)
        split_candidates: list[float] = []
        for k in range(1, n_beats):
            t_split = t0 + (t1 - t0) * (k / n_beats)
            if t_split - t0 >= min_span and t1 - t_split >= min_span:
                split_candidates.append(t_split)
        # A bar whose beat mapping is very short still allows the middle split.
        if not split_candidates and n_beats >= 2:
            split_candidates.append((t0 + t1) * 0.5)

        for t_split in split_candidates:
            sa = min(max(t0, 0.0), max(duration, 0.0))
            sm = min(max(t_split, 0.0), max(duration, 0.0))
            sb = min(max(t1, 0.0), max(duration, 0.0))
            if sm - sa < 0.05 or sb - sm < 0.05:
                continue
            seg1 = _segment_chroma(chroma, times, sa, sm)
            seg2 = _segment_chroma(chroma, times, sm, sb)
            bass1 = _segment_chroma(bass_chroma, bass_times, sa, sm)
            bass2 = _segment_chroma(bass_chroma, bass_times, sm, sb)
            s1, r1, q1, c1 = _best_segment(seg1, bass1, key_pcs, tonic_pc)
            s2, r2, q2, c2 = _best_segment(seg2, bass2, key_pcs, tonic_pc)
            w1 = (sm - sa) / max(t1 - t0, 1e-6)
            w2 = 1.0 - w1
            total = w1 * s1 + w2 * s2 - BEAT_SPLIT_PENALTY
            # Nudge the split toward the middle beat when scores tie.
            beat_idx = int(round((t_split - t0) / max(t1 - t0, 1e-6) * n_beats))
            total -= 0.004 * abs(beat_idx - n_beats / 2.0)
            if total > best_total + 0.005:
                best_total = total
                best_chords = [
                    {
                        "pc": int(r1),
                        "quality": q1,
                        "startBeat": 0,
                        "startRatio": 0.0,
                        "confidence": round(c1, 4),
                    },
                    {
                        "pc": int(r2),
                        "quality": q2,
                        "startBeat": beat_idx,
                        "startRatio": round((t_split - t0) / max(t1 - t0, 1e-6), 4),
                        "confidence": round(c2, 4),
                    },
                ]

        # If both halves chose the same chord, keep a single chord for the bar.
        if (
            len(best_chords) == 2
            and best_chords[0]["pc"] == best_chords[1]["pc"]
            and best_chords[0]["quality"] == best_chords[1]["quality"]
        ):
            best_chords = [
                {
                    "pc": best_chords[0]["pc"],
                    "quality": best_chords[0]["quality"],
                    "startBeat": 0,
                    "startRatio": 0.0,
                    "confidence": round(max(best1_conf, best_chords[0]["confidence"]), 4),
                }
            ]

        bars.append(
            {
                "index": index,
                "start": round(t0, 4),
                "end": round(t1, 4),
                "chords": best_chords,
            }
        )

    return {
        "version": 1,
        "sourceKey": source_key,
        "sourceKeyMode": source_mode,
        "source": source,
        "bpm": tempo.get("bpm"),
        "timeSignature": tempo.get("timeSignature"),
        "bars": bars,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("project", type=Path, help="project directory (with job.json/stems)")
    ap.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="output JSON path (default: <project>/chords.json)",
    )
    ap.add_argument(
        "--force",
        action="store_true",
        help="overwrite an existing chords.json",
    )
    args = ap.parse_args()
    project = args.project.resolve()
    if not project.is_dir():
        raise SystemExit(f"not a project directory: {project}")
    out = (args.output or (project / "chords.json")).resolve()
    if out.is_file() and not args.force:
        print(f"chords cache exists: {out}")
        return
    data = recognize(project)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"wrote {out}: {len(data['bars'])} bars, source={data.get('source')}, "
        f"key={data.get('sourceKey')} {data.get('sourceKeyMode')}"
    )


if __name__ == "__main__":
    main()
