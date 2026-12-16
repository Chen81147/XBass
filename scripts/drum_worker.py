#!/usr/bin/env python3
"""Transcribe an isolated drum stem with Dettato's drum model.

The backend starts this script with the project's root `.venv` Python.  The
bass workflow resamples to 16 kHz and deliberately skips drums; this worker
keeps the stem at its original rate (Demucs writes 44.1 kHz) because the drum
model reads the 7.8-20 kHz band.  Output is a GM channel-10 MIDI file plus a
small JSON summary used by the backend and the notation converter.

Progress lines use the same ``@@XBASS@@`` prefix as the other workers.
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any

import mido
import numpy as np

from device_utils import pick_device

PREFIX = "@@XBASS@@"
DEFAULT_MAX_RSS_MB = 8192.0
MIN_SOURCE_RATE = 40000


def emit(event: str, **fields: Any) -> None:
    print(PREFIX + json.dumps({"event": event, **fields}, ensure_ascii=False), flush=True)


def rss_mb() -> float:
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
    return round(rss_mb() + (mps_mb() or 0.0), 1)


def emit_stage(stage: str, fraction: float, detail: str, **extra: Any) -> None:
    emit(
        "stage",
        stage=stage,
        fraction=round(max(0.0, min(1.0, float(fraction))), 4),
        detail=detail,
        mem_mb=total_mem_mb(),
        rss_mb=rss_mb(),
        mps_mb=mps_mb(),
        **extra,
    )


def maybe_hf_offline() -> None:
    """Skip the Hub update check once the drum checkpoint is cached."""
    root = Path(os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface").expanduser()
    if (root / "hub" / "models--kobimusic--dettato-drums").is_dir():
        os.environ.setdefault("HF_HUB_OFFLINE", "1")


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
    """Keep each model pass well below the worker memory watchdog.

    The drum model's attention cost grows quadratically with the chunk length,
    so a full 6-minute song can allocate many gigabytes at once. Short chunks
    are slower but safe on 16 GB machines.
    """
    ram = total_ram_gb()
    if ram >= 32:
        return 90.0
    if ram >= 24:
        return 60.0
    return 30.0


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
    # Avoid a tiny final sliver that costs a full model pass for almost no audio.
    min_tail = max(8.0, min(20.0, chunk * 0.25))
    if len(starts) > 1 and total - starts[-1] < min_tail:
        starts[-1] = max(starts[-2] + 1.0, total - min_tail)
    return starts


def dedupe_hits(hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop duplicate hits of the same drum/key within 35 ms (boundary safety)."""
    ordered = sorted(hits, key=lambda hit: (float(hit["onset"]), int(hit["pitch"])))
    kept: list[dict[str, Any]] = []
    for hit in ordered:
        duplicate = False
        for prev in reversed(kept[-12:]):
            if (
                int(prev["pitch"]) == int(hit["pitch"])
                and abs(float(prev["onset"]) - float(hit["onset"])) <= 0.035
            ):
                if float(hit.get("velocity", 0.0)) > float(prev.get("velocity", 0.0)):
                    prev.update(hit)
                duplicate = True
                break
        if not duplicate:
            kept.append(dict(hit))
    return kept


def empty_cache() -> None:
    gc.collect()
    try:
        import torch

        if hasattr(torch, "mps") and torch.backends.mps.is_available():
            torch.mps.empty_cache()
        if hasattr(torch, "cuda") and torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:  # noqa: BLE001
        pass


def start_memory_monitor(limit_mb: float) -> threading.Event:
    stop = threading.Event()

    def monitor() -> None:
        while not stop.wait(2.0):
            mem = total_mem_mb()
            if limit_mb and mem > limit_mb:
                message = f"内存占用 {mem:.0f} MB 超过上限 {limit_mb:.0f} MB；鼓谱生成已中止"
                print(message, file=sys.stderr, flush=True)
                emit("error", message=message)
                os._exit(2)

    threading.Thread(target=monitor, daemon=True).start()
    return stop


def write_drum_midi(path: Path, hits: list[dict[str, Any]]) -> None:
    """Write one channel-10 track on a fixed 120 BPM / 480 TPQ timeline."""
    ticks_per_beat = 480
    ticks_per_second = ticks_per_beat * 2  # 120 BPM
    mid = mido.MidiFile(ticks_per_beat=ticks_per_beat)
    track = mido.MidiTrack()
    mid.tracks.append(track)
    track.append(mido.MetaMessage("track_name", name="Drums", time=0))
    track.append(mido.MetaMessage("set_tempo", tempo=500000, time=0))
    track.append(mido.MetaMessage("time_signature", numerator=4, denominator=4, time=0))

    events: list[tuple[int, int, int, int]] = []
    for hit in hits:
        onset = max(0.0, float(hit["onset"]))
        pitch = int(hit["pitch"])
        velocity = int(round(float(hit.get("velocity", 0.8)) * 127))
        velocity = max(1, min(127, velocity))
        on_tick = int(round(onset * ticks_per_second))
        off_tick = max(on_tick + 1, int(round((onset + 0.05) * ticks_per_second)))
        # note_off (kind 0) sorts before note_on at the same tick.
        events.append((on_tick, 1, pitch, velocity))
        events.append((off_tick, 0, pitch, 0))
    events.sort(key=lambda item: (item[0], item[1], item[2]))

    last_tick = 0
    for tick, kind, pitch, velocity in events:
        delta = tick - last_tick
        last_tick = tick
        if kind == 1:
            track.append(
                mido.Message("note_on", channel=9, note=pitch, velocity=velocity, time=delta)
            )
        else:
            track.append(
                mido.Message("note_off", channel=9, note=pitch, velocity=0, time=delta)
            )
    track.append(mido.MetaMessage("end_of_track", time=0))
    path.parent.mkdir(parents=True, exist_ok=True)
    mid.save(str(path))


def main() -> int:
    parser = argparse.ArgumentParser(description="XBass Dettato drum worker")
    parser.add_argument("input", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--device", default=None)
    parser.add_argument(
        "--max-rss-mb",
        type=float,
        default=float(os.environ.get("XBASS_MAX_WORKER_MB") or DEFAULT_MAX_RSS_MB),
    )
    parser.add_argument(
        "--chunk-seconds",
        type=float,
        default=float(os.environ.get("XBASS_DRUM_CHUNK_SECONDS") or 0.0),
    )
    parser.add_argument(
        "--overlap-seconds",
        type=float,
        default=float(os.environ.get("XBASS_DRUM_CHUNK_OVERLAP_SECONDS") or 0.0),
    )
    args = parser.parse_args()

    started = time.time()
    audio_path = args.input.expanduser().resolve()
    out_dir = args.out.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    device = args.device or pick_device()
    last_emit = [0.0]

    def stage(name: str, fraction: float, detail: str, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - last_emit[0] < 0.45:
            return
        last_emit[0] = now
        emit_stage(name, fraction, detail)

    maybe_hf_offline()
    stop_monitor = start_memory_monitor(float(args.max_rss_mb))

    stage("load", 0.05, "加载鼓点模型（首次会下载权重）", force=True)
    from dettato import audio as A
    from dettato.drums import DrumTranscriber

    try:
        drums = DrumTranscriber.from_pretrained(device)
    except Exception:
        if str(device) == "cpu":
            raise
        print(f"drum worker: device {device} failed, retrying on CPU", flush=True)
        drums = DrumTranscriber.from_pretrained("cpu")
        device = "cpu"
    stage("load", 1.0, f"模型已加载（{device}）", force=True)

    stage("audio", 0.0, "读取鼓轨音频", force=True)
    audio = A.load(str(audio_path))
    sr = int(audio.rate)
    seconds = float(audio.seconds)
    if sr < MIN_SOURCE_RATE:
        raise RuntimeError(
            f"鼓轨采样率 {sr} Hz 低于 {MIN_SOURCE_RATE} Hz，鼓点模型无法识别高频鼓件"
        )
    chunk = args.chunk_seconds or auto_chunk_seconds()
    chunk = max(5.0, min(chunk, max(5.0, seconds)))
    overlap = args.overlap_seconds or min(6.0, max(2.0, chunk * 0.15))
    overlap = max(0.5, min(overlap, max(0.5, chunk - 1.0)))
    starts = chunk_starts(seconds, chunk, overlap)
    stage(
        "audio",
        1.0,
        f"音频 {seconds:.0f}s · {sr // 1000} kHz · {len(starts)} 段",
        force=True,
    )
    emit("audio", seconds=round(seconds, 2), chunks=len(starts))
    print(
        f"drum-worker: {seconds:.1f}s at {sr} Hz on {device} -> {audio_path.name}; "
        f"{len(starts)} chunk(s) of {chunk:.0f}s, overlap {overlap:.1f}s",
        flush=True,
    )

    # Keep a short floor so the bar never sits at zero while the model runs.
    stage("transcribe", 0.02, "识别鼓点中", force=True)
    stage("transcribe", 0.05, "识别鼓点中（底鼓 / 军鼓 / 镲片 / 通鼓）", force=True)
    raw_hits: list[dict[str, Any]] = []
    infos: list[dict[str, Any]] = []
    total_chunks = len(starts)
    if total_chunks == 1:
        chunk_hits = drums.transcribe(audio.samples, sr)
        infos.append(dict(getattr(drums, "last_info", {}) or {}))
        for hit in chunk_hits:
            raw_hits.append(dict(hit))
        empty_cache()
    else:
        samples = audio.samples
        for index, start in enumerate(starts):
            end = min(seconds, start + chunk)
            if end - start < 0.25:
                continue
            lo = max(0, int(round(start * sr)))
            hi = min(len(samples), int(round(end * sr)))
            if hi <= lo:
                continue
            frac = index / total_chunks
            stage(
                "transcribe",
                frac,
                f"第 {index + 1}/{total_chunks} 段 · 识别鼓点中",
                force=True,
            )
            chunk_hits = drums.transcribe(samples[lo:hi], sr)
            infos.append(dict(getattr(drums, "last_info", {}) or {}))
            # Each chunk owns the middle of its overlap with its neighbours;
            # discarding the first/last half-overlap avoids boundary artefacts.
            keep_lo = 0.0 if index == 0 else overlap / 2.0
            keep_hi = (end - start) if index == total_chunks - 1 else max(
                keep_lo, (end - start) - overlap / 2.0
            )
            for hit in chunk_hits:
                local = float(hit["onset"])
                if local < keep_lo or local >= keep_hi:
                    continue
                raw_hits.append(
                    {
                        "onset": round(start + local, 4),
                        "pitch": int(hit["pitch"]),
                        "velocity": round(float(hit.get("velocity", 0.8)), 3),
                    }
                )
            print(
                f"drum chunk {index + 1}/{total_chunks} "
                f"({start:.0f}-{end:.0f}s): {len(chunk_hits)} hits",
                flush=True,
            )
            empty_cache()
        del samples
    del audio
    empty_cache()
    hits = sorted(
        dedupe_hits(raw_hits),
        key=lambda hit: (hit["onset"], hit["pitch"]),
    )
    stage("transcribe", 1.0, f"识别到 {len(hits)} 个鼓点", force=True)

    models = [info.get("model") for info in infos if info.get("model")]
    model = max(set(models), key=models.count) if models else None
    routers = [float(info["router"]) for info in infos if info.get("router") is not None]
    info = {
        "model": model,
        "router": round(sum(routers) / len(routers), 4) if routers else None,
    }

    stage("save", 0.3, "写出鼓谱 MIDI", force=True)
    midi_path = out_dir / "drums.mid"
    write_drum_midi(midi_path, hits)
    summary = {
        "hitCount": len(hits),
        "pitches": sorted({hit["pitch"] for hit in hits}),
        "seconds": round(seconds, 2),
        "sampleRate": sr,
        "device": device,
        "model": info.get("model"),
        "router": info.get("router"),
        "elapsed": round(time.time() - started, 1),
    }
    (out_dir / "drums.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    stage("save", 1.0, f"写出 {midi_path.name}", force=True)

    elapsed = time.time() - started
    print(
        f"drum-worker: {seconds:.1f}s in {elapsed:.0f}s -> {midi_path} "
        f"({len(hits)} hits, model={info.get('model')})",
        flush=True,
    )
    emit(
        "done",
        seconds=round(seconds, 2),
        hits=len(hits),
        tracks=[{"name": "Drums", "notes": len(hits)}],
        notes=len(hits),
        chunks=len(starts),
        elapsed=round(elapsed, 1),
        model=info.get("model"),
    )
    stop_monitor.set()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001 - worker boundary
        traceback.print_exc()
        emit("error", message=f"{type(exc).__name__}: {exc}")
