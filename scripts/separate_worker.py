#!/usr/bin/env python3
"""Separate a mix into stems with Demucs.

The FastAPI backend starts this script with the project's root `.venv` Python.
Like ``dettato_worker.py`` it prints progress as JSON lines prefixed with
``@@XBASS@@`` so the backend can update the job and the browser.

Why a worker instead of ``demucs`` CLI: the CLI wants torchaudio for decoding,
which in turn wants TorchCodec (not installed). We decode with libsndfile,
resample with soxr and call ``demucs.apply.apply_model`` directly, which keeps
the dependency list small and lets us emit progress and enforce a memory
watchdog.

Output (inside ``--out``):

    bass.wav     mono 16-bit, the stem that Dettato transcribes
    drums.mp3    stereo 192 kbps, preview only
    vocals.mp3
    other.mp3
    separation.json   model, device, timings, file sizes, peak memory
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

import numpy as np

from device_utils import pick_device

PREFIX = "@@XBASS@@"
DEFAULT_MAX_RSS_MB = 8192.0
MP3_BITRATE = 192
PREVIEW_STEMS = ("drums", "vocals", "other")

# Demucs fetches its checkpoints through huggingface_hub. The backend already
# sets this default for every worker; do it here too so running the script by
# hand behaves the same on networks where huggingface.co is unreachable.
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
# Keep separation off the Hugging Face Hub: cached weights load from the local
# HF cache, and any missing checkpoint falls back to Meta's CDN
# (dl.fbaipublicfiles.com). That avoids HF download quotas entirely.
os.environ.setdefault("HF_HUB_OFFLINE", "1")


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
    """Emit ``stage`` events on a 0..1 scale, throttled to ~2 per second."""

    def __init__(self, max_rss_mb: float):
        self.max_rss_mb = max_rss_mb
        self._last_emit = 0.0
        self._last_detail = ""

    def stage(self, fraction: float, detail: str, *, force: bool = False) -> None:
        now = time.monotonic()
        fraction = max(0.0, min(1.0, float(fraction)))
        if not force and detail == self._last_detail and now - self._last_emit < 0.5:
            return
        self._last_emit = now
        self._last_detail = detail
        mem = total_mem_mb()
        if self.max_rss_mb and mem > self.max_rss_mb:
            raise MemoryError(
                f"内存占用 {mem:.0f} MB 超过上限 {self.max_rss_mb:.0f} MB；"
                "请关闭其他应用或改用更小的模型后重试"
            )
        emit(
            "stage",
            stage="separate",
            fraction=round(fraction, 4),
            detail=detail,
            mem_mb=mem,
            rss_mb=rss_mb(),
            mps_mb=mps_mb(),
        )


def start_memory_monitor(limit_mb: float) -> threading.Event:
    """Kill the worker before the whole Mac starts swapping, even during a long call."""
    stop = threading.Event()

    def monitor() -> None:
        while not stop.wait(2.0):
            mem = total_mem_mb()
            if limit_mb and mem > limit_mb:
                message = (
                    f"内存占用 {mem:.0f} MB 超过上限 {limit_mb:.0f} MB；"
                    "请关闭其他应用或改用更小的模型后重试"
                )
                print(message, file=sys.stderr, flush=True)
                emit("error", message=message)
                os._exit(2)

    threading.Thread(target=monitor, daemon=True).start()
    return stop


# --------------------------------------------------------------------------- audio io


def load_audio(path: Path) -> tuple[np.ndarray, int]:
    """Decode any supported file to float32 ``(channels, samples)`` at its own rate."""
    import soundfile as sf

    data, rate = sf.read(str(path), dtype="float32", always_2d=True)
    return np.ascontiguousarray(data.T), int(rate)


def resample(x: np.ndarray, rate: int, target: int) -> np.ndarray:
    if rate == target or len(x) == 0:
        return x
    import soxr

    return np.stack(
        [soxr.resample(ch, rate, target, quality="HQ") for ch in x]
    ).astype(np.float32)


def _ensure_stereo(x: np.ndarray) -> np.ndarray:
    if x.shape[0] == 1:
        return np.repeat(x, 2, axis=0)
    return x[:2]


def save_wav(path: Path, wav: np.ndarray, rate: int, *, mono: bool = False) -> None:
    import soundfile as sf

    data = wav.mean(axis=0) if mono else wav.T
    sf.write(str(path), np.clip(data, -1.0, 1.0), rate, subtype="PCM_16")


def save_mp3(path: Path, wav: np.ndarray, rate: int, bitrate: int = MP3_BITRATE) -> None:
    import lameenc

    x = _ensure_stereo(wav)
    pcm = np.clip(x.T, -1.0, 1.0)
    pcm16 = (pcm * 32767.0).astype("<i2")
    enc = lameenc.Encoder()
    enc.set_bit_rate(bitrate)
    enc.set_in_sample_rate(rate)
    enc.set_channels(x.shape[0])
    enc.set_quality(2)
    data = enc.encode(pcm16.tobytes()) + enc.flush()
    path.write_bytes(bytes(data))


# --------------------------------------------------------------------------- separation


def segment_callback(progress: Progress, total_samples: int, rate: int):
    """Demucs calls back once per internal segment; use it for progress."""

    def callback(data: dict[str, Any]) -> None:
        if data.get("state") != "end":
            return
        offset = float(data.get("segment_offset") or 0.0)
        fraction = 0.1 + 0.8 * min(1.0, offset / max(1.0, float(total_samples)))
        seconds = offset / max(1, rate)
        progress.stage(fraction, f"分离中 · 已处理 {fmt_time(seconds)}")

    return callback


def run_model(mix: np.ndarray, rate: int, model_name: str, device: str, overlap: float,
              shifts: int, progress: Progress) -> tuple[dict[str, np.ndarray], int, str, float]:
    """Return ``{stem: (channels, samples)}`` plus rate, device actually used, peak MB."""
    import torch
    from demucs.pretrained import get_model

    progress.stage(0.02, "加载 Demucs 模型（首次会下载权重）", force=True)
    model = get_model(model_name)
    model.eval()
    target_rate = int(model.samplerate)
    sources = list(model.sources)

    x = resample(mix, rate, target_rate)
    x = _ensure_stereo(x)
    if model.audio_channels == 1:
        x = x.mean(axis=0, keepdims=True)
    wav = torch.from_numpy(np.ascontiguousarray(x))

    # Normalise like the Demucs CLI does; the model was trained on this scale.
    ref = wav.mean(0)
    mean = float(ref.mean())
    std = float(ref.std()) or 1.0
    wav = (wav - mean) / std

    from demucs.apply import apply_model

    def attempt(torch_device: str):
        model.to(torch_device)
        with torch.no_grad():
            return apply_model(
                model,
                wav[None],
                device=torch_device,
                shifts=shifts,
                split=True,
                overlap=overlap,
                progress=False,
                callback=segment_callback(progress, wav.shape[-1], target_rate),
            )

    used = device
    progress.stage(0.1, f"分离中（{device}）", force=True)
    try:
        out = attempt(device)
    except MemoryError:
        # Watchdog verdict, not a device quirk: retrying on CPU would just
        # thrash the machine again.
        raise
    except Exception as exc:  # noqa: BLE001 - MPS is still the fragile path
        if device == "cpu":
            raise
        print(f"separation on {device} failed ({type(exc).__name__}: {exc}); retrying on cpu",
              file=sys.stderr, flush=True)
        emit("warning", message=f"{device} 分离失败，已回退 CPU：{type(exc).__name__}")
        empty_cache()
        used = "cpu"
        progress.stage(0.1, "分离中（CPU 回退）", force=True)
        out = attempt("cpu")

    peak = total_mem_mb()
    out = out * std + mean
    stems = {name: out[0][i].cpu().numpy() for i, name in enumerate(sources)}
    del out, wav
    model.to("cpu")
    del model
    empty_cache()
    return stems, target_rate, used, peak


# --------------------------------------------------------------------------- main


def main() -> int:
    parser = argparse.ArgumentParser(description="XBass Demucs separation worker")
    parser.add_argument("input", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    # The old "precision" tier (htdemucs_ft) is gone. Map stale configs back to
    # htdemucs instead of failing argparse, matching the backend's behaviour.
    env_model = (os.environ.get("XBASS_SEPARATOR_MODEL") or "htdemucs").strip()
    if env_model not in {"htdemucs"}:
        env_model = "htdemucs"
    parser.add_argument(
        "--model",
        default=env_model,
        help="local Demucs checkpoint (htdemucs only)",
    )
    parser.add_argument("--device", default=None)
    parser.add_argument(
        "--overlap",
        type=float,
        default=float(os.environ.get("XBASS_SEPARATOR_OVERLAP") or 0.25),
    )
    parser.add_argument(
        "--shifts",
        type=int,
        default=int(os.environ.get("XBASS_SEPARATOR_SHIFTS") or 1),
    )
    parser.add_argument(
        "--max-rss-mb",
        type=float,
        default=float(
            os.environ.get("XBASS_SEPARATE_MAX_MB")
            or os.environ.get("XBASS_MAX_WORKER_MB")
            or DEFAULT_MAX_RSS_MB
        ),
    )
    args = parser.parse_args()
    if args.model != "htdemucs":
        # Old .env files or scripts may still pass htdemucs_ft. It is gone;
        # fall back to htdemucs instead of failing the whole job.
        print(
            f"separate-worker: model {args.model!r} is no longer supported; "
            "using htdemucs",
            flush=True,
        )
        args.model = "htdemucs"

    audio_path = args.input.expanduser().resolve()
    out_dir = args.out.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    device = args.device or pick_device()
    started = time.time()
    progress = Progress(float(args.max_rss_mb))
    monitor_stop = start_memory_monitor(float(args.max_rss_mb))

    progress.stage(0.01, "读取音频", force=True)
    mix, rate = load_audio(audio_path)
    seconds = mix.shape[1] / rate
    emit("audio", seconds=round(seconds, 2))
    progress.stage(0.03, f"音频 {fmt_time(seconds)} · {rate} Hz", force=True)

    stems, out_rate, used, peak = run_model(
        mix,
        rate,
        args.model,
        device,
        args.overlap,
        args.shifts,
        progress,
    )
    del mix

    progress.stage(0.92, "写出分轨文件", force=True)
    files: dict[str, dict[str, Any]] = {}
    for name in ("bass",) + PREVIEW_STEMS:
        if name not in stems:
            raise RuntimeError(f"Demucs 没有输出 {name} 轨（模型 {args.model}）")
        wav = stems[name]
        if name == "bass":
            path = out_dir / "bass.wav"
            save_wav(path, wav, out_rate, mono=True)
        else:
            path = out_dir / f"{name}.mp3"
            save_mp3(path, wav, out_rate)
        files[name] = {
            "name": name,
            "file": path.name,
            "bytes": path.stat().st_size,
            "channels": 1 if name == "bass" else int(min(2, wav.shape[0])),
            "kbps": None if name == "bass" else MP3_BITRATE,
        }
        progress.stage(0.92 + 0.06 * len(files) / 4, f"写出 {path.name}", force=True)
    del stems

    elapsed = time.time() - started
    summary = {
        "model": args.model,
        "device": used,
        "requestedDevice": device,
        "overlap": args.overlap,
        "shifts": args.shifts,
        "sampleRate": out_rate,
        "seconds": round(seconds, 2),
        "elapsed": round(elapsed, 1),
        "peakMemoryMB": peak,
        "files": files,
        "stems": ["bass", *PREVIEW_STEMS],
    }
    (out_dir / "separation.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    progress.stage(1.0, f"分轨完成 · {args.model} · {fmt_time(elapsed)}", force=True)
    print(
        f"separate: {fmt_time(seconds)} with {args.model} on {used} in {elapsed:.0f}s "
        f"(peak {peak:.0f} MB) -> {out_dir}",
        flush=True,
    )
    emit(
        "done",
        seconds=round(seconds, 2),
        model=args.model,
        device=used,
        elapsed=round(elapsed, 1),
        stems=[
            {"name": name, "bytes": info["bytes"], "file": info["file"]}
            for name, info in files.items()
        ],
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
            type(exc).__name__ == "LibsndfileError"
            or "Unspecified internal error" in str(exc)
            or "cannot read this file" in str(exc)
        ):
            message = (
                "无法读取音频文件：文件可能已损坏或不完整，"
                f"请用 ffmpeg 重新转码后再上传（{message}）"
            )
        emit("error", message=message)
        raise SystemExit(1)
