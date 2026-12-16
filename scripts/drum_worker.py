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
    stage("audio", 1.0, f"音频 {seconds:.0f}s · {sr // 1000} kHz", force=True)
    emit("audio", seconds=round(seconds, 2), chunks=1)
    print(
        f"drum-worker: {seconds:.1f}s at {sr} Hz on {device} -> {audio_path.name}",
        flush=True,
    )

    stage("transcribe", 0.05, "识别鼓点中", force=True)
    # Keep a short floor so the bar never sits at zero while the model runs.
    stage("transcribe", 0.15, "识别鼓点中（底鼓 / 军鼓 / 镲片 / 通鼓）", force=True)
    hits = drums.transcribe(audio.samples, sr)
    del audio
    gc.collect()
    try:
        import torch

        if hasattr(torch, "mps") and torch.backends.mps.is_available():
            torch.mps.empty_cache()
        if hasattr(torch, "cuda") and torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:  # noqa: BLE001
        pass
    stage("transcribe", 1.0, f"识别到 {len(hits)} 个鼓点", force=True)

    hits = sorted(
        (
            {
                "onset": round(float(hit["onset"]), 4),
                "pitch": int(hit["pitch"]),
                "velocity": round(float(hit.get("velocity", 0.8)), 3),
            }
            for hit in hits
        ),
        key=lambda hit: (hit["onset"], hit["pitch"]),
    )
    info = getattr(drums, "last_info", {}) or {}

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
        chunks=1,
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
