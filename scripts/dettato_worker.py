#!/usr/bin/env python3
"""Run Dettato for XBass with progress events and memory-safe chunking.

The FastAPI backend starts this script with the project's root `.venv` Python.
It keeps `vendor/dettato` untouched and prints progress as JSON lines prefixed
with ``@@XBASS@@`` so the backend can update the job and the browser.

Long recordings are processed in overlapping chunks. This bounds the memory
the transcriber needs at once; a song can be arbitrarily long without one huge
allocation. The chunks are merged back into one MIDI file.
"""

from __future__ import annotations

import argparse
import gc
import json
import math
import os
import subprocess
import sys
import threading
import time
import traceback
import types
from pathlib import Path
from typing import Any

import numpy as np

from device_utils import pick_device

PREFIX = "@@XBASS@@"
SR = 16000
LONG_AUDIO_SECONDS = 250.0
DEFAULT_MAX_RSS_MB = 8192.0


# --------------------------------------------------------------------------- progress


def emit(event: str, **fields: Any) -> None:
    payload = {"event": event, **fields}
    print(PREFIX + json.dumps(payload, ensure_ascii=False), flush=True)


def fmt_time(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    minutes, sec = divmod(seconds, 60)
    return f"{minutes}:{sec:02d}" if minutes else f"{sec}s"


def rss_mb() -> float:
    """Current RSS in MB (psutil works on macOS, Linux and Windows)."""
    try:
        import psutil

        return round(psutil.Process().memory_info().rss / (1024 * 1024), 1)
    except Exception:  # noqa: BLE001
        pass
    try:
        import resource

        value = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        if sys.platform == "darwin":
            value /= 1024 * 1024
        else:
            value /= 1024
        return round(value, 1)
    except Exception:  # noqa: BLE001
        return 0.0


def mps_mb() -> float | None:
    try:
        import torch

        if hasattr(torch, "mps") and torch.backends.mps.is_available():
            return round(torch.mps.driver_allocated_memory() / (1024 * 1024), 1)
    except Exception:  # noqa: BLE001
        pass
    return None


def total_mem_mb() -> float:
    """Approximate pressure: process RSS plus memory the MPS driver holds."""
    return round(rss_mb() + (mps_mb() or 0.0), 1)


def empty_cache() -> None:
    try:
        import torch

        if hasattr(torch, "mps") and torch.backends.mps.is_available():
            torch.mps.empty_cache()
        if hasattr(torch, "cuda") and torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:  # noqa: BLE001
        pass
    gc.collect()


class Progress:
    def __init__(self, total_chunks: int, total_seconds: float, max_rss_mb: float):
        self.total_chunks = max(1, total_chunks)
        self.total_seconds = max(0.0, total_seconds)
        self.max_rss_mb = max_rss_mb
        self.chunk_index = 0
        self.chunk_start = 0.0
        self.chunk_length = 0.0
        self._last_emit = 0.0
        self._last_stage = ""
        self.max_processed = 0.0

    def begin_chunk(self, index: int, start: float, length: float) -> None:
        self.chunk_index = index
        self.chunk_start = start
        self.chunk_length = length

    def stage(self, stage: str, fraction: float, detail: str = "", *, force: bool = False) -> None:
        now = time.monotonic()
        fraction = max(0.0, min(1.0, float(fraction)))
        if not force and stage == self._last_stage and now - self._last_emit < 0.45:
            return
        self._last_emit = now
        self._last_stage = stage
        rss = rss_mb()
        mps = mps_mb()
        mem = round(rss + (mps or 0.0), 1)
        if self.max_rss_mb and mem > self.max_rss_mb:
            raise MemoryError(
                f"内存占用 {mem:.0f} MB 超过上限 {self.max_rss_mb:.0f} MB；"
                "请减小 XBASS_CHUNK_SECONDS 后重试"
            )
        emit(
            "stage",
            stage=stage,
            fraction=round(fraction, 4),
            detail=detail,
            mem_mb=mem,
            rss_mb=rss,
            mps_mb=mps,
        )

    def chunk_stage(self, sub: float, phase: str, processed: float | None = None, *, force: bool = False) -> None:
        sub = max(0.0, min(1.0, sub))
        if processed is None:
            # 0..0.75 of a chunk is the transcriber window pass; the rest is
            # repair/group/drums, during which the whole chunk is "processed".
            processed = self.chunk_length * (sub / 0.75 if sub <= 0.75 else 1.0)
        processed = min(self.chunk_length, max(0.0, processed))
        overall_done = min(self.total_seconds, self.chunk_start + processed)
        # Chunks overlap. Keep the "已处理" text monotonic even when the next
        # chunk starts a few seconds before the previous one ended.
        overall_done = max(self.max_processed, overall_done)
        self.max_processed = overall_done
        fraction = (self.chunk_index + sub) / self.total_chunks
        detail = (
            f"第 {self.chunk_index + 1}/{self.total_chunks} 段 · {phase} · "
            f"已处理 {fmt_time(overall_done)} / {fmt_time(self.total_seconds)}"
        )
        self.stage("transcribe", fraction, detail, force=force)


# --------------------------------------------------------------------------- source info / chunk size


def total_ram_gb() -> float:
    try:
        if sys.platform == "darwin":
            out = subprocess.run(
                ["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=3
            ).stdout.strip()
            if out:
                return int(out) / (1024**3)
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) / (1024**2)
    except Exception:  # noqa: BLE001
        pass
    return 16.0


def auto_chunk_seconds() -> float:
    # The transcriber's working set grows with chunk length. These values keep
    # the MPS/CPU peak below the default 8 GB watchdog on a 16 GB Mac, and are
    # deliberately conservative: slower is better than a system-wide freeze.
    ram = total_ram_gb()
    if ram >= 32:
        return 90.0
    if ram >= 24:
        return 60.0
    if ram >= 16:
        return 30.0
    if ram >= 12:
        return 30.0
    return 20.0


def maybe_hf_offline(bass_only: bool = False) -> None:
    """Skip the Hugging Face update check when all weights are already cached.

    On a slow network that check takes about 80 seconds before every job, even
    though the weights are local. A fresh install (incomplete cache) stays
    online and downloads normally.

    In ``bass`` mode only the transcriber and the evidence repairer are used;
    the grouper and drum checkpoints are never loaded.
    """
    hf_home = os.environ.get("HF_HOME")
    # Check only the cache that will actually be used. If HF_HOME points at an
    # incomplete project cache, stay online and let it download there.
    root = Path(hf_home).expanduser() if hf_home else Path.home() / ".cache" / "huggingface"
    hub = root / "hub"
    names = ("dettato", "dettato-evidence")
    if not bass_only:
        names = names + ("dettato-grouper", "dettato-drums")
    if all(_repo_cached(hub, f"models--kobimusic--{name}") for name in names):
        os.environ.setdefault("HF_HUB_OFFLINE", "1")


def _repo_cached(hub: Path, repo_dir: str) -> bool:
    """True only when a snapshot actually contains the weight file."""
    for snapshot in (hub / repo_dir).glob("snapshots/*"):
        if (snapshot / "model.safetensors").is_file():
            return True
    return False


def audio_seconds(path: Path) -> float:
    """Fast duration probe; falls back to the same loader Dettato uses."""
    try:
        import soundfile as sf

        info = sf.info(str(path))
        if info.samplerate:
            return float(info.frames) / float(info.samplerate)
    except Exception:  # noqa: BLE001
        pass
    from dettato import audio as A

    return float(A.load(str(path)).seconds)


def chunk_starts(total: float, chunk: float, overlap: float) -> list[float]:
    if total <= chunk:
        return [0.0]
    step = max(1.0, chunk - overlap)
    starts: list[float] = []
    start = 0.0
    while True:
        starts.append(start)
        if start + chunk >= total - 0.5:
            break
        start += step

    # Avoid a tiny final sliver (e.g. the last 4 s of a song) that costs a full
    # model pass for almost no audio. Never pull the last start back further
    # than ``chunk`` seconds, otherwise the final audio tail is left uncovered.
    min_tail = min(chunk, max(12.0, min(30.0, chunk * 0.25)))
    if len(starts) > 1 and total - starts[-1] < min_tail:
        starts[-1] = max(starts[-2] + 1.0, total - min_tail)
    return starts


# --------------------------------------------------------------------------- merge chunks


def _merge_chunk_notes(
    chunks: list[tuple[np.ndarray, float, float]],
) -> np.ndarray:
    """Merge notes from overlapping chunks without losing real detections.

    Duplicates are matched only across *different* chunks, within a short
    onset tolerance, and only when the same pitch is reported by both. Notes
    that a single chunk detected are always kept, even near an edge. For a
    same-onset pitch conflict across chunks, the chunk farther from its edge
    wins; otherwise the first detection stays and the duplicate extends its
    duration/velocity conservatively. Notes inside one chunk are never merged,
    so fast repeated plucks survive.
    """
    if not chunks:
        return np.empty((0, 4), dtype=np.float64)
    if len(chunks) == 1:
        return np.asarray(chunks[0][0], dtype=np.float64).copy()

    tolerance = 0.05
    tagged: list[tuple[float, int, float, np.ndarray]] = []
    for ci, (notes, start, end) in enumerate(chunks):
        for raw in np.asarray(notes, dtype=np.float64):
            note = raw.copy()
            t = float(note[0])
            margin = min(t - float(start), float(end) - t)
            tagged.append((t, ci, margin, note))
    tagged.sort(key=lambda item: (item[0], item[1]))

    merged: list[dict[str, Any]] = []
    for t, ci, margin, note in tagged:
        pitch = int(note[2])
        match_idx: int | None = None
        conflict_idx: int | None = None
        for idx in range(len(merged) - 1, -1, -1):
            entry = merged[idx]
            if t - entry["t"] > tolerance:
                break
            if ci in entry["chunks"]:
                continue
            if pitch == entry["pitch"]:
                match_idx = idx
                break
            if conflict_idx is None:
                conflict_idx = idx

        if match_idx is not None:
            entry = merged[match_idx]
            prev = entry["note"]
            prev_dur = float(prev[1] - prev[0])
            note_dur = float(note[1] - note[0])
            velocity = max(float(prev[3]), float(note[3]))
            entry["chunks"].add(ci)
            if note_dur > prev_dur:
                note[3] = velocity
                entry["note"] = note
            else:
                prev[1] = max(float(prev[1]), float(note[1]))
                prev[3] = velocity
            continue

        if conflict_idx is not None:
            entry = merged[conflict_idx]
            entry["chunks"].add(ci)
            if margin > entry["margin"] + 1e-6:
                entry.update(t=t, pitch=pitch, margin=margin, note=note)
            continue

        merged.append(
            {
                "t": t,
                "pitch": pitch,
                "margin": margin,
                "note": note,
                "chunks": {ci},
            }
        )

    if not merged:
        return np.empty((0, 4), dtype=np.float64)
    merged.sort(key=lambda entry: float(entry["note"][0]))
    return np.asarray([entry["note"] for entry in merged], dtype=np.float64)


def _sanitize_same_pitch_notes(notes: np.ndarray) -> np.ndarray:
    """Resolve same-pitch overlaps before writing MIDI.

    The frame decoder/repairer can emit two notes of the same pitch whose
    onsets/offsets touch or overlap by a tick, and duplicate onsets from the
    same chunk. Standard MIDI writers then interleave their note_on/note_off
    events, so readers cannot pair them correctly without a polyphonic queue.
    Deduplicate near-simultaneous same-pitch notes and trim each note's end to
    the next same-pitch onset; this keeps the repeated plucks intact while
    making bass.mid unambiguous for every consumer.
    """
    arr = np.asarray(notes, dtype=np.float64)
    if arr.size == 0:
        return arr.reshape(0, 4)
    arr = arr.reshape(-1, 4)
    by_pitch: dict[int, list[np.ndarray]] = {}
    for row in arr:
        by_pitch.setdefault(int(row[2]), []).append(row.copy())
    cleaned: list[np.ndarray] = []
    for rows in by_pitch.values():
        rows.sort(key=lambda row: (float(row[0]), -float(row[1])))
        kept: list[np.ndarray] = []
        for row in rows:
            if kept and float(row[0]) - float(kept[-1][0]) < 0.03:
                kept[-1][1] = max(float(kept[-1][1]), float(row[1]))
                kept[-1][3] = max(float(kept[-1][3]), float(row[3]))
                continue
            kept.append(row)
        for prev, nxt in zip(kept, kept[1:]):
            if float(nxt[0]) < float(prev[1]):
                prev[1] = max(float(prev[0]), float(nxt[0]))
        for row in kept:
            if float(row[1]) <= float(row[0]):
                row[1] = float(row[0]) + 0.02
        cleaned.extend(kept)
    cleaned.sort(key=lambda row: (float(row[0]), int(row[2]), float(row[1])))
    return np.asarray(cleaned, dtype=np.float64)


def merge_results(results: list[tuple[Any, float]], total_seconds: float, source: str):
    """Merge per-chunk Transcriptions into one Transcription."""
    from dettato.pipeline import Track, Transcription

    if len(results) == 1:
        result = results[0][0]
        result.source = source
        result.seconds = total_seconds
        return result

    merged: dict[tuple[str, int, bool], list[tuple[np.ndarray, float, float]]] = {}
    for result, start in results:
        chunk_end = float(start) + float(getattr(result, "seconds", 0.0) or 0.0)
        for track in result.tracks:
            notes = np.asarray(track.notes, dtype=np.float64).copy()
            if len(notes) == 0:
                continue
            notes[:, 0] += start
            notes[:, 1] += start
            key = (track.name, int(track.program), bool(track.is_drum))
            merged.setdefault(key, []).append((notes, float(start), chunk_end))

    tracks: list[Any] = []
    for (name, program, is_drum), chunks in merged.items():
        notes = _merge_chunk_notes(chunks)
        if len(notes):
            tracks.append(Track(name, program, notes, is_drum=is_drum))
    tracks.sort(key=lambda t: (bool(t.is_drum), t.name))

    info = {
        "chunked": True,
        "chunks": len(results),
        "chunk_seconds": None,
        "notes": {"grouped": int(sum(len(t.notes) for t in tracks))},
    }
    mode = next((r.info.get("mode") for r, _ in results if r.info.get("mode")), None)
    if mode:
        info["mode"] = mode
    return Transcription(source, float(total_seconds), tracks, info)


# --------------------------------------------------------------------------- bass-only transcription


def transcribe_bass(self, source, rate: int | None = None):
    """Transcribe an isolated bass stem as one bass track.

    Dettato's grouper is trained on full mixes. On a bass-only stem it often
    assigns perfectly good notes to ``cello`` / ``flute`` / ``synth bass``; the
    tab converter only keeps ``electric bass``, so those notes were silently
    lost (18% of the pitched notes in a sample song). The drum model also runs
    on bass audio and produces meaningless hits.

    This path keeps the transcriber + evidence repairer (the expensive and
    useful stages) and skips the grouper and drums entirely. Every repaired
    note becomes part of one ``Electric Bass`` track.
    """
    from dettato import audio as A
    from dettato.grouper import retune
    from dettato.pipeline import Track, Transcription

    if isinstance(source, (str, os.PathLike)):
        name, a = str(source), A.load(str(source))
    else:
        if rate is None:
            raise ValueError("pass the sample rate with an array")
        name, a = "<array>", A.Audio(np.asarray(source, np.float32), int(rate))

    x = a.at(16000)
    delta, strength, shift, r = retune.ratio(x)
    y = retune.resample(x, r) if shift else x
    host = len(y) > LONG_AUDIO_SECONDS * SR and str(self.device).startswith("cuda")

    # Only the repairer's hidden tap is needed. Requesting the grouper's extra
    # "stem" tap would allocate a large float16 buffer for nothing.
    maps, taps = self.transcriber.run(
        y,
        hop_frac=0.25,
        batch=2,
        taps=("hidden",),
        buf_device="cpu" if host else None,
    )
    rep, res, rinfo = self.repairer.from_run(self.transcriber, maps, taps.pop("hidden"))
    del maps, taps

    if r != 1.0:
        rep = {
            **rep,
            "onset": np.asarray(rep["onset"], np.float64) * r,
            "offset": np.asarray(rep["offset"], np.float64) * r,
        }

    onset = np.asarray(rep["onset"], np.float64)
    offset = np.maximum(np.asarray(rep["offset"], np.float64), onset + 0.02)
    pitch = np.asarray(rep["pitch"], np.int64)
    score = np.asarray(rep.get("score", np.ones(len(onset))), np.float64)
    velocity = np.clip(np.round(20 + 107 * score), 1, 127).astype(np.int64)

    order = np.lexsort((pitch, onset))
    notes = np.stack(
        [onset[order], offset[order], pitch[order], velocity[order]], axis=1
    ).astype(np.float64)
    track = Track("Electric Bass", 33, notes)
    info = {
        "notes": {
            "transcribed": rinfo["transcribed"],
            "dropped": rinfo["dropped"],
            "inserted": rinfo["inserted"],
            "grouped": int(len(notes)),
        },
        "tuning_cents": round(float(delta), 2),
        "mode": "bass",
    }
    return Transcription(name, a.seconds, [track], info)


# --------------------------------------------------------------------------- instrumentation


def install_instrumentation(progress: Progress, bass_only: bool = False) -> None:
    """Patch the pinned Dettato classes at runtime; vendor/ stays untouched."""
    from dettato.transcriber import Transcriber

    original_windows = Transcriber.windows
    original_run = Transcriber.run

    def windows(self, audio, hop_frac=0.25, *args, **kwargs):
        W, Fw, T, starts, pad, g_pad = self._layout(len(audio), hop_frac)
        total = max(1, len(starts))
        done = 0
        try:
            for item in original_windows(self, audio, hop_frac, *args, **kwargs):
                yield item
                done += len(item[0])
                fraction = min(1.0, done / total)
                progress.chunk_stage(
                    0.75 * fraction,
                    "转录中",
                    processed=(len(audio) / SR) * fraction,
                )
        except BaseException:
            raise
        else:
            progress.chunk_stage(0.75, "修复音符", force=True)

    def run(self, audio, *args, **kwargs):
        # Dettato's own long-audio host-buffer path is CUDA-only. Enable it for
        # any long chunk (MPS/CPU) so one giant device allocation is avoided.
        if len(audio) > LONG_AUDIO_SECONDS * SR and kwargs.get("buf_device") is None:
            kwargs["buf_device"] = "cpu"
        return original_run(self, audio, *args, **kwargs)

    Transcriber.windows = windows
    Transcriber.run = run

    if not bass_only:
        from dettato.drums import DrumTranscriber

        original_drums = DrumTranscriber.transcribe

        def drums(self, audio, sr=None):
            progress.chunk_stage(0.8, "识别鼓点中", force=True)
            result = original_drums(self, audio, sr) if sr is not None else original_drums(self, audio)
            progress.chunk_stage(0.9, "整理鼓点 / 轨道", force=True)
            return result

        DrumTranscriber.transcribe = drums


def start_memory_monitor(limit_mb: float) -> threading.Event:
    """Kill the worker before the whole Mac starts swapping, even during a long call."""
    stop = threading.Event()

    def monitor() -> None:
        while not stop.wait(2.0):
            mem = total_mem_mb()
            if limit_mb and mem > limit_mb:
                message = (
                    f"内存占用 {mem:.0f} MB 超过上限 {limit_mb:.0f} MB；"
                    "请减小 XBASS_CHUNK_SECONDS 后重试"
                )
                print(message, file=sys.stderr, flush=True)
                emit("error", message=message)
                os._exit(2)

    threading.Thread(target=monitor, daemon=True).start()
    return stop


# --------------------------------------------------------------------------- main


def main() -> int:
    parser = argparse.ArgumentParser(description="XBass Dettato worker")
    parser.add_argument("input", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--device", default=None)
    parser.add_argument(
        "--mode",
        choices=("auto", "bass"),
        default="auto",
        help="auto = full Dettato (grouper + drums); "
        "bass = isolated bass stem, one Electric Bass track, no grouper/drums",
    )
    parser.add_argument(
        "--max-rss-mb",
        type=float,
        default=float(os.environ.get("XBASS_MAX_WORKER_MB") or DEFAULT_MAX_RSS_MB),
    )
    parser.add_argument(
        "--chunk-seconds",
        type=float,
        default=float(os.environ.get("XBASS_CHUNK_SECONDS") or 0.0),
    )
    parser.add_argument(
        "--overlap-seconds",
        type=float,
        default=float(os.environ.get("XBASS_CHUNK_OVERLAP_SECONDS") or 0.0),
    )
    args = parser.parse_args()

    audio_path = args.input.expanduser().resolve()
    out_dir = args.out.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    device = args.device or pick_device()
    bass_only = args.mode == "bass"
    started = time.time()

    progress = Progress(1, 0.0, float(args.max_rss_mb))
    maybe_hf_offline(bass_only)
    install_instrumentation(progress, bass_only)
    monitor_stop = start_memory_monitor(float(args.max_rss_mb))

    progress.stage("load", 0.05, "加载 Dettato 模型（首次会下载权重）", force=True)
    from dettato.pipeline import Dettato

    if bass_only:
        from dettato.evidence import EvidenceRepairer
        from dettato.transcriber import Transcriber

        model = Dettato(
            Transcriber.from_pretrained(device),
            EvidenceRepairer.from_pretrained(device),
            None,
            None,
            device,
        )
        model.transcribe = types.MethodType(transcribe_bass, model)
    else:
        model = Dettato.from_pretrained(device)
    progress.stage("load", 1.0, f"模型已加载（{device}）", force=True)

    progress.stage("audio", 0.0, "读取音频信息", force=True)
    seconds = audio_seconds(audio_path)
    progress.stage("audio", 1.0, f"音频 {fmt_time(seconds)}", force=True)

    chunk = args.chunk_seconds or auto_chunk_seconds()
    # A wider overlap keeps the chunk edges (where model predictions are least
    # stable) further from the midpoint ownership boundary used during merge.
    # This adds ~12% model time for the default 30 s chunks without raising
    # peak memory, and avoids the 3-second reliable zone of the old 4 s overlap.
    overlap = args.overlap_seconds or min(12.0, max(4.0, min(8.0, chunk * 0.3)))
    starts = chunk_starts(seconds, chunk, overlap)

    progress.total_chunks = len(starts)
    progress.total_seconds = seconds
    emit("audio", seconds=round(seconds, 2), chunks=len(starts))
    print(
        f"dettato-worker: {fmt_time(seconds)} on {device}; mode={args.mode}; "
        f"{len(starts)} chunk(s) of {chunk:.0f}s, overlap {overlap:.0f}s",
        flush=True,
    )

    results: list[tuple[Any, float]] = []
    if len(starts) == 1:
        progress.begin_chunk(0, 0.0, seconds)
        progress.chunk_stage(0.0, "转录中", force=True)
        result = model.transcribe(str(audio_path))
        result.source = str(audio_path)
        progress.chunk_stage(1.0, "分段完成", force=True)
        results.append((result, 0.0))
        empty_cache()
    else:
        from dettato import audio as A

        audio = A.load(str(audio_path))
        samples = audio.samples
        rate = audio.rate
        for index, start in enumerate(starts):
            end = min(seconds, start + chunk)
            if end - start < 0.25:
                continue
            lo = max(0, int(round(start * rate)))
            hi = min(len(samples), int(round(end * rate)))
            chunk_audio = samples[lo:hi]
            progress.begin_chunk(index, start, end - start)
            progress.chunk_stage(0.0, "转录中", force=True)
            result = model.transcribe(chunk_audio, rate)
            result.source = str(audio_path)
            progress.chunk_stage(1.0, "分段完成", force=True)
            results.append((result, start))
            tracks = ", ".join(f"{t.name} ({len(t.notes)})" for t in result.tracks)
            print(
                f"chunk {index + 1}/{len(starts)} ({start:.0f}-{end:.0f}s): {tracks}",
                flush=True,
            )
            empty_cache()
        del audio, samples

    if not results:
        raise RuntimeError("没有可用的音频分段")

    progress.stage("save", 0.0, "合并分段并写出 MIDI", force=True)
    merged = merge_results(results, seconds, str(audio_path))
    for track in merged.tracks:
        track.notes = _sanitize_same_pitch_notes(track.notes)
    midi_path = out_dir / "bass.mid"
    merged.save_midi(str(midi_path))
    summary_path = out_dir / "summary.json"
    summary_path.write_text(
        json.dumps(merged.summary(), ensure_ascii=False, indent=1), encoding="utf-8"
    )
    progress.stage("save", 1.0, f"写出 {midi_path.name}", force=True)

    tracks = ", ".join(f"{t.name} ({len(t.notes)})" for t in merged.tracks)
    elapsed = time.time() - started
    print(
        f"dettato: {fmt_time(seconds)} in {elapsed:.0f}s -> {midi_path}: {tracks}",
        flush=True,
    )
    emit(
        "done",
        seconds=round(seconds, 2),
        tracks=[{"name": t.name, "notes": int(len(t.notes))} for t in merged.tracks],
        notes=int(sum(len(t.notes) for t in merged.tracks)),
        chunks=len(results),
        elapsed=round(elapsed, 1),
    )
    monitor_stop.set()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001 - worker boundary
        traceback.print_exc()
        message = f"{type(exc).__name__}: {exc}"
        if (
            type(exc).__name__ in {"AudioError", "LibsndfileError"}
            or "Unspecified internal error" in str(exc)
            or "cannot read this file" in str(exc)
        ):
            message = (
                "无法读取音频文件：文件可能已损坏或不完整，"
                f"请用 ffmpeg 重新转码后再上传（{message}）"
            )
        emit("error", message=message)
        raise SystemExit(1)