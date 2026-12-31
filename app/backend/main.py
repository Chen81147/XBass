"""XBass local API.

Endpoints:
  POST /api/transcribe          upload audio, start a background job
  GET  /api/jobs                recent jobs
  GET  /api/jobs/{id}           poll job status/progress
  GET  /api/jobs/{id}/log       read the job log
  GET  /api/projects/{id}/gp    download the generated .gp
  PUT  /api/projects/{id}/gp    save an edited .gp from the browser
  GET  /api/projects/{id}/alphatex
  GET  /api/projects/{id}/midi
"""

from __future__ import annotations

from collections import deque
import json
import importlib.util
import logging
import math
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Any

from fastapi import (
    BackgroundTasks,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import xbass_logging  # noqa: E402


def _read_version() -> str:
    """One version string for the FastAPI app and ``/api/health``.

    Packaged builds ship a ``VERSION`` file next to ``app/``; source checkouts
    fall back to ``app/web/package.json`` so the two never drift.
    """
    marker = ROOT / "VERSION"
    try:
        if marker.is_file():
            text = marker.read_text("utf-8").strip()
            if text:
                return text
    except OSError:
        pass
    try:
        data = json.loads((ROOT / "app" / "web" / "package.json").read_text("utf-8"))
        return str(data.get("version") or "0.0.0")
    except Exception:  # noqa: BLE001 - a version string is never fatal
        return "0.0.0"


APP_VERSION = _read_version()
# External-client contract version (MCP): independent from the app version.
API_VERSION = "1.1"

app = FastAPI(title="XBass API", version=APP_VERSION)


def _load_dotenv(path: Path) -> None:
    """Load simple KEY=VALUE lines from .env without an extra dependency."""
    if not path.is_file():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


_load_dotenv(ROOT / ".env")

# Import after .env so XBASS_HOME from a manual package launch is honored too.
import components as component_manager  # noqa: E402

# Packaged builds set XBASS_HOME to a writable per-user directory; the source
# checkout keeps everything inside the repo as before.
_HOME = (os.environ.get("XBASS_HOME") or "").strip()
HOME_DIR = Path(_HOME).expanduser() if _HOME else None
DATA_ROOT = HOME_DIR / "data" if HOME_DIR else ROOT / "data"
DATA_INPUT = DATA_ROOT / "input"
DATA_OUTPUT = DATA_ROOT / "output"
PROJECTS = DATA_OUTPUT / "projects"
WEB_DIST = ROOT / "app" / "web" / "dist"
LOGS = (HOME_DIR / "logs") if HOME_DIR else (ROOT / "scripts" / "logs")
VENV = ROOT / ".venv"

# Packaged slim builds install heavy packages and tools into XBASS_HOME.  Put
# those paths in front of the bundled runtime before workers are spawned.
if component_manager.packaged_mode():
    os.environ.update(component_manager.env())


def _venv_bin(name: str) -> Path:
    """Locate a console script in the pipeline venv or bundled runtime."""
    override = (os.environ.get("XBASS_BIN") or "").strip()
    if override:
        suffix = ".exe" if os.name == "nt" else ""
        return Path(override).expanduser() / f"{name}{suffix}"
    candidate = (
        VENV / "Scripts" / f"{name}.exe"
        if os.name == "nt"
        else VENV / "bin" / name
    )
    if candidate.exists():
        return candidate
    # Packaged build: the bundled interpreter already runs the backend.
    suffix = ".exe" if os.name == "nt" else ""
    return Path(sys.executable).parent / f"{name}{suffix}"


def _venv_python() -> Path:
    override = (os.environ.get("XBASS_PYTHON") or "").strip()
    if override:
        return Path(override).expanduser()
    candidate = (
        VENV / "Scripts" / "python.exe"
        if os.name == "nt"
        else VENV / "bin" / "python"
    )
    if candidate.is_file():
        return candidate
    # Packaged build: reuse the interpreter that is running the backend.
    return Path(sys.executable)


def _module_exists(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:  # noqa: BLE001
        return False


def _no_window() -> dict[str, Any]:
    """Keep console children invisible when the backend runs under pythonw."""
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def _resolve_device() -> str:
    """Honor XBASS_DEVICE, otherwise probe the pipeline venv for MPS/CUDA.

    The backend venv is deliberately small and does not include torch, so the
    probe runs with the root .venv Python. If the probe cannot run (missing
    venv, broken driver), fall back to the old macOS/CPU default.
    """
    override = (os.environ.get("XBASS_DEVICE") or "").strip()
    if override:
        return override

    probe = ROOT / "scripts" / "detect_device.py"
    python = _venv_python()
    if probe.is_file() and python.is_file():
        try:
            out = subprocess.run(
                [str(python), str(probe)],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=30,
                creationflags=(
                    getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    if os.name == "nt"
                    else 0
                ),
            )
            lines = (out.stdout or "").strip().splitlines()
            if lines and lines[-1] in {"mps", "cuda", "cpu"}:
                return lines[-1]
        except Exception:  # noqa: BLE001
            pass

    return "mps" if platform.system() == "Darwin" else "cpu"


DETTATO = _venv_bin("dettato")
PYTHON = _venv_python()
WORKER = ROOT / "scripts" / "dettato_worker.py"
SEPARATOR = ROOT / "scripts" / "separate_worker.py"


def _node_path() -> str:
    override = (os.environ.get("XBASS_NODE") or "").strip()
    if override:
        return override
    return component_manager.tool_path("node") or "node"


def _dev_ffmpeg_path() -> str | None:
    """Locate the ffmpeg binary shipped by ``imageio-ffmpeg`` in source mode.

    Dev backend venv is tiny and does not install imageio-ffmpeg, so first try
    importing it, then look inside the pipeline ``.venv`` site-packages where
    ``setup.sh`` installs it.
    """
    try:
        import imageio_ffmpeg  # type: ignore

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return str(exe)
    except Exception:  # noqa: BLE001
        pass
    sites: list[Path] = []
    for base in (VENV, ROOT / ".venv"):
        try:
            sites.append(base / "Lib" / "site-packages")
            sites.extend((base / "lib").glob("python*/site-packages"))
        except OSError:
            continue
    pattern = "ffmpeg*.exe" if os.name == "nt" else "ffmpeg*"
    for site in sites:
        bindir = site / "imageio_ffmpeg" / "binaries"
        if not bindir.is_dir():
            continue
        for candidate in sorted(bindir.glob(pattern)):
            if candidate.is_file():
                return str(candidate)
    return None


def _ffmpeg_path() -> str | None:
    override = (os.environ.get("XBASS_FFMPEG") or "").strip()
    if override:
        return override
    found = component_manager.tool_path("ffmpeg")
    if found:
        return found
    return _dev_ffmpeg_path()


NODE = _node_path()
FFMPEG = _ffmpeg_path()
DEVICE = _resolve_device()
PROGRESS_PREFIX = "@@XBASS@@"
# Local Demucs checkpoint. The old fine-tuned bag (htdemucs_ft) was removed:
# it is roughly 11x slower on M2 and was not a clear quality win for bass
# tablature. Any "precision" selector in old clients is mapped back to this.
SEPARATOR_MODEL = "htdemucs"
SEPARATOR_MODELS = (SEPARATOR_MODEL,)


def _env_flag(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


SEPARATE_DEFAULT = _env_flag("XBASS_SEPARATE", True)
SEPARATE_FALLBACK = _env_flag("XBASS_SEPARATE_FALLBACK", True)
SEPARATE_MODEL_DEFAULT = (os.environ.get("XBASS_SEPARATOR_MODEL") or SEPARATOR_MODEL).strip()
if SEPARATE_MODEL_DEFAULT not in SEPARATOR_MODELS:
    SEPARATE_MODEL_DEFAULT = SEPARATOR_MODEL
SEPARATE_DEVICE = (os.environ.get("XBASS_SEPARATOR_DEVICE") or DEVICE).strip() or DEVICE


def _refresh_runtime() -> None:
    """Re-resolve paths and devices after the first-run component install."""
    global PYTHON, NODE, FFMPEG, DEVICE, SEPARATE_DEVICE, DETTATO
    for key, value in component_manager.env().items():
        os.environ[key] = value
    PYTHON = _venv_python()
    NODE = _node_path()
    FFMPEG = _ffmpeg_path()
    DETTATO = _venv_bin("dettato")
    DEVICE = _resolve_device()
    SEPARATE_DEVICE = (os.environ.get("XBASS_SEPARATOR_DEVICE") or DEVICE).strip() or DEVICE


def _total_ram_gb() -> float:
    try:
        import psutil

        return psutil.virtual_memory().total / (1024**3)
    except Exception:  # noqa: BLE001
        pass
    try:
        if platform.system() == "Darwin":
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


def _default_max_worker_mb() -> int:
    # Leave roughly half of RAM for macOS, the browser and the audio editor.
    return int(max(6144, min(12288, _total_ram_gb() * 1024 * 0.5)))


MAX_WORKER_MB = int(os.environ.get("XBASS_MAX_WORKER_MB") or _default_max_worker_mb())
# Hard cap for one upload.  Agents may hand us lossless rips; 100 MB covers a
# 10-minute 24-bit/96 kHz WAV and still keeps a stuck upload from filling disk.
MAX_UPLOAD_MB = int(os.environ.get("XBASS_MAX_UPLOAD_MB") or 100)
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024
# Project folder / job id length.  Long enough for "歌手 - 歌名 (Live)", short
# enough to keep the project list tidy.
PROJECT_SLUG_MAX = 40

for p in (DATA_INPUT, DATA_OUTPUT, PROJECTS, LOGS):
    p.mkdir(parents=True, exist_ok=True)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# --------------------------------------------------------------------------- logging


class _DropPollingAccessLog(logging.Filter):
    """Keep uvicorn's access log useful: progress polling every 0.8 s drowns it out."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001 - never break logging
            return True
        return not (
            "GET /api/jobs/" in msg
            or "GET /api/jobs " in msg
            or "GET /health" in msg
            or "GET /v1/models" in msg
        )


logger = logging.getLogger("xbass")
xbass_logging.setup_logging(LOGS)
APP_LOG, ERROR_LOG = xbass_logging.log_paths(LOGS)

logging.getLogger("uvicorn.access").addFilter(_DropPollingAccessLog())


def _error_ref() -> str:
    return f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"


@app.exception_handler(StarletteHTTPException)
async def _http_exception_handler(request: Request, exc: StarletteHTTPException):
    if exc.status_code >= 500:
        logger.error(
            "HTTP %s %s %s: %s",
            exc.status_code,
            request.method,
            request.url.path,
            exc.detail,
        )
    headers = getattr(exc, "headers", None)
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
        headers=headers,
    )


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception):
    ref = _error_ref()
    logger.error(
        "unhandled error ref=%s %s %s",
        ref,
        request.method,
        request.url.path,
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": (
                f"服务器内部错误（ref: {ref}），详情已写入 "
                f"logs/{xbass_logging.ERROR_LOG_NAME}。"
            ),
            "ref": ref,
        },
    )


@app.post("/api/client-log")
async def client_log(request: Request) -> dict[str, str]:
    """Record frontend-reported failures in xbass.err.log for offline diagnosis."""
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        raw = (await request.body())[:4000].decode("utf-8", errors="replace")
        payload = {"message": raw}
    if not isinstance(payload, dict):
        payload = {"message": str(payload)}
    logger.error(
        "client error: %s",
        json.dumps(payload, ensure_ascii=False)[:4000],
    )
    return {"ok": "true"}

# --------------------------------------------------------------------------- job state

# Project folders are named after the uploaded file so users can recognise
# them in data/output/projects.  Legacy 8-hex job ids still satisfy this
# pattern, so old projects keep working after the change.
JOB_ID_RE = re.compile(r'^[^\x00-\x1f/\\<>:"|?*#%]{1,120}$')


def _valid_job_id(job_id: str) -> bool:
    return bool(job_id) and job_id not in {".", ".."} and bool(JOB_ID_RE.fullmatch(job_id))


class JobCancelled(Exception):
    """Raised inside ``run_job`` when the user asks to stop a job."""


def _cancel_event(job_id: str) -> threading.Event:
    with ACTIVE_LOCK:
        return CANCEL_EVENTS.setdefault(job_id, threading.Event())


def _raise_if_cancelled(job_id: str) -> None:
    with ACTIVE_LOCK:
        event = CANCEL_EVENTS.get(job_id)
    if event is not None and event.is_set():
        raise JobCancelled(job_id)


def _stop_active_proc(job_id: str) -> None:
    """Terminate the worker currently running for ``job_id`` (if any)."""
    with ACTIVE_LOCK:
        proc = ACTIVE_PROCS.get(job_id)
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
    except Exception:  # noqa: BLE001 - already gone
        return

    def _wait_then_kill() -> None:
        try:
            proc.wait(timeout=8)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass

    threading.Thread(target=_wait_then_kill, daemon=True).start()

JOBS: dict[str, dict[str, Any]] = {}
LOCK = threading.RLock()
JOB_SEMAPHORE = threading.Semaphore(1)  # one Dettato at a time: models are memory-hungry
ACTIVE_PROCS: dict[str, subprocess.Popen[str]] = {}
ACTIVE_LOCK = threading.Lock()
# One cooperative cancel flag per job.  A running worker is killed; a queued
# job notices the flag as soon as it gets the semaphore slot and exits without
# loading any model.
CANCEL_EVENTS: dict[str, threading.Event] = {}
SHUTTING_DOWN = threading.Event()
_TERMINATING = threading.Event()
_PREV_SIGNAL_HANDLERS: dict[int, Any] = {}

STAGE_LABELS = {
    "queued": "排队中",
    "upload": "上传中",
    "audio": "读取音频",
    "load": "加载模型",
    "separate": "分离音轨",
    "transcribe": "转录中",
    "save": "写出 MIDI",
    "beat": "检测 BPM&拍号",
    "midi": "MIDI → alphaTex",
    "alphatex": "alphaTex → Guitar Pro",
    "gp7": "生成 GP 文件",
    "done": "完成",
    "error": "失败",
    "interrupted": "已中断",
    "cancelled": "已取消",
}

# The stable pipeline shown in the UI. Internal worker stages are folded into
# these groups so the map does not flicker through load/audio/save transitions.
PIPELINE: list[tuple[str, str]] = [
    ("separate", "分轨"),
    ("transcribe", "转录"),
    ("beat", "检测 BPM&拍号"),
    ("midi", "指法转谱"),
    ("export", "生成 GP 文件"),
]

STAGE_GROUPS: dict[str, str] = {
    "queued": "separate",
    "upload": "separate",
    "separate": "separate",
    "load": "transcribe",
    "audio": "transcribe",
    "transcribe": "transcribe",
    "save": "transcribe",
    "beat": "beat",
    "midi": "midi",
    "alphatex": "export",
    "gp7": "export",
}

TERMINAL_STAGES = {"done", "error", "interrupted", "cancelled"}

# Overall progress range for each worker stage. "transcribe" covers the whole
# stem separation plus the Dettato pass, including repair/group/drums, and may
# contain multiple chunks. Splitting the 8..88 band roughly by expected cost:
# Demucs is a single fast pass, Dettato is the long one.
STAGE_RANGES: dict[str, tuple[float, float]] = {
    "queued": (0.0, 0.0),
    "upload": (0.0, 3.0),
    "load": (0.0, 4.0),
    "audio": (4.0, 7.0),
    "separate": (7.0, 37.0),
    "transcribe": (37.0, 86.0),
    "save": (86.0, 88.0),
    "beat": (88.0, 91.0),
    "midi": (91.0, 95.0),
    "alphatex": (95.0, 97.0),
    "gp7": (97.0, 100.0),
    "done": (100.0, 100.0),
    "error": (100.0, 100.0),
    "interrupted": (100.0, 100.0),
    "cancelled": (100.0, 100.0),
}


def _now() -> float:
    return time.time()


def _project_dir(job_id: str) -> Path:
    return PROJECTS / job_id


def _job_file(job_id: str) -> Path:
    return _project_dir(job_id) / "job.json"


def _persist(job_id: str) -> None:
    """Write job.json atomically. Caller must hold LOCK."""
    data = JOBS.get(job_id)
    if not data:
        return
    path = _job_file(job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _close_history_entry(history: dict[str, Any], key: str, status: str, now: float) -> None:
    entry = history.get(key)
    if not entry or entry.get("status") != "running":
        return
    entry["status"] = status
    entry["endedAt"] = now
    entry["duration"] = round(max(0.0, now - float(entry.get("startedAt") or now)), 1)


def _set(job_id: str, **kwargs: Any) -> dict[str, Any]:
    with LOCK:
        job = JOBS.setdefault(job_id, {})
        now = _now()
        if "stage" in kwargs:
            stage = str(kwargs["stage"])
            previous = str(job.get("stage") or "")
            history = job.setdefault("stageHistory", {})
            if stage != previous:
                previous_key = STAGE_GROUPS.get(previous)
                next_key = STAGE_GROUPS.get(stage)
                if stage in TERMINAL_STAGES:
                    # Terminal stages close every open node with the matching
                    # outcome; do not mark the previous group as success first
                    # (that would hide a cancelled/interrupted transcription).
                    status = {
                        "done": "success",
                        "error": "failed",
                        "interrupted": "aborted",
                        "cancelled": "aborted",
                    }[stage]
                    for key in history:
                        _close_history_entry(history, key, status, now)
                elif previous_key and previous_key != next_key:
                    _close_history_entry(history, previous_key, "success", now)

                if stage not in TERMINAL_STAGES and next_key:
                    entry = history.setdefault(next_key, {"startedAt": now})
                    if entry.get("status") not in ("success", "failed", "aborted", "skipped"):
                        entry["status"] = "running"
                        entry.setdefault("startedAt", now)

                job["stageStartedAt"] = now
                job["stageFraction"] = float(kwargs.get("stageFraction") or 0.0)
            elif "stageFraction" in kwargs:
                job["stageFraction"] = float(kwargs["stageFraction"] or 0.0)

        # Attach the newest detail line to whichever pipeline node is active.
        if "detail" in kwargs:
            key = STAGE_GROUPS.get(str(kwargs.get("stage") or job.get("stage") or ""))
            if key:
                entry = job.setdefault("stageHistory", {}).setdefault(
                    key, {"startedAt": now, "status": "running"}
                )
                entry["detail"] = str(kwargs["detail"])[:400]

        job.update(kwargs)
        job["updatedAt"] = now
        _persist(job_id)
        return dict(job)


def _mark_stage(
    job_id: str,
    key: str,
    status: str,
    *,
    detail: str | None = None,
) -> None:
    """Force a pipeline node into a final state (used for graceful fallbacks)."""
    with LOCK:
        job = JOBS.get(job_id)
        if not job:
            return
        now = _now()
        entry = job.setdefault("stageHistory", {}).setdefault(key, {})
        entry["status"] = status
        entry.setdefault("startedAt", now)
        entry["endedAt"] = now
        entry["duration"] = round(max(0.0, now - float(entry["startedAt"])), 1)
        if detail:
            entry["detail"] = detail
        _persist(job_id)


def _abort_running_history(job: dict[str, Any]) -> None:
    now = _now()
    history = job.get("stageHistory")
    if not isinstance(history, dict):
        return
    for entry in history.values():
        if entry.get("status") != "running":
            continue
        entry["status"] = "aborted"
        entry["endedAt"] = now
        entry["duration"] = round(max(0.0, now - float(entry.get("startedAt") or now)), 1)


def _overall_progress(stage: str, fraction: float, *, after_separate: bool = False) -> float:
    """Map a worker stage fraction to the 0..100 pipeline bar.

    Dettato always starts with load/audio events. When Demucs already ran, those
    must not jump the bar back to 3%: they are folded into the tail of the
    "转录 / 分轨" group instead.
    """
    if after_separate:
        ranges = {
            "load": (37.0, 39.0),
            "audio": (39.0, 40.0),
            "transcribe": (40.0, 86.0),
            "save": (86.0, 88.0),
        }
        if stage in ranges:
            lo, hi = ranges[stage]
            fraction = max(0.0, min(1.0, fraction))
            return round(lo + (hi - lo) * fraction, 1)
    lo, hi = STAGE_RANGES.get(stage, (0.0, 0.0))
    fraction = max(0.0, min(1.0, fraction))
    return round(lo + (hi - lo) * fraction, 1)


def _estimate_eta(job: dict[str, Any], now: float) -> float | None:
    if job.get("status") != "running":
        return 0.0 if job.get("status") == "done" else None

    progress = float(job.get("progress") or 0.0)
    if progress <= 0.5:
        return None

    stage = str(job.get("stage") or "")
    if stage in ("queued", "upload", "load", "audio"):
        return None
    stage_started = float(job.get("stageStartedAt") or job.get("startedAt") or now)
    stage_elapsed = max(0.0, now - stage_started)
    audio_seconds = float(job.get("audioSeconds") or 0.0)

    if stage in ("transcribe", "separate"):
        fraction = float(job.get("stageFraction") or 0.0)
        if fraction > 0.02:
            remaining = stage_elapsed * (1.0 - fraction) / fraction
            return max(1.0, remaining + 5.0)
        if audio_seconds > 0:
            # First estimate before the first progress event. Host buffers and
            # chunking are slower than the original 30 s benchmark, and Demucs
            # is a single pass (roughly a third of the transcription cost).
            speed = 0.95 if stage == "transcribe" else 0.35
            return max(10.0, audio_seconds * speed + 12.0)
    if progress >= 96.0:
        return 3.0

    started = float(job.get("startedAt") or job.get("createdAt") or now)
    elapsed = max(0.1, now - started)
    return max(5.0, elapsed * (100.0 - progress) / max(progress, 1.0))


GROUP_RANGES: dict[str, tuple[float, float]] = {
    "separate": (0.0, 37.0),
    "transcribe": (37.0, 88.0),
    "beat": (88.0, 91.0),
    "midi": (91.0, 95.0),
    "export": (95.0, 100.0),
}


def _derive_stage_status(key: str, job: dict[str, Any]) -> str:
    """Approximate a pipeline map for jobs recorded before stageHistory existed."""
    status = str(job.get("status") or "queued")
    current = STAGE_GROUPS.get(str(job.get("stage") or ""))
    progress = float(job.get("progress") or 0.0)
    lo, hi = GROUP_RANGES[key]
    if status == "queued":
        return "pending"
    if status == "done":
        return "success"
    if key == current:
        if status == "error":
            return "failed"
        if status in ("interrupted", "cancelled"):
            return "aborted"
        return "running"
    if progress >= hi:
        return "success"
    return "pending"


def _public_stages(job: dict[str, Any]) -> list[dict[str, Any]]:
    history = job.get("stageHistory")
    current = STAGE_GROUPS.get(str(job.get("stage") or ""))
    progress = float(job.get("progress") or 0.0)
    nodes: list[dict[str, Any]] = []
    for key, label in PIPELINE:
        entry = history.get(key) if isinstance(history, dict) else None
        if isinstance(entry, dict):
            node: dict[str, Any] = {
                "key": key,
                "label": label,
                "status": entry.get("status") or "pending",
            }
            for field in ("startedAt", "endedAt", "duration", "detail"):
                if entry.get(field) is not None:
                    node[field] = entry[field]
        else:
            node = {
                "key": key,
                "label": label,
                "status": _derive_stage_status(key, job),
            }
            if key == "beat" and not history:
                # Jobs recorded before tempo detection existed: keep the map
                # honest instead of pretending they were measured.
                node["status"] = "skipped"
                node["detail"] = "旧任务未检测 BPM"
            if key == "separate":
                if job.get("separationFailed"):
                    node["status"] = "warn"
                    node["detail"] = "已回退整首混音"
                elif job.get("inputMode") == "stems":
                    # The user supplied a bass stem, so Demucs never ran.
                    node["status"] = "skipped"
                    node["detail"] = "使用上传贝斯轨"
                elif job.get("separate") is False or (
                    str(job.get("status") or "") == "done" and not job.get("separation")
                ):
                    # Projects transcribed before stem separation was added, or
                    # API callers that explicitly disabled separation.
                    node["status"] = "skipped"
                    node["detail"] = "未分轨"
            if node["status"] == "running":
                # Fraction of the whole group, not of the current worker stage:
                # the "分轨" and "转录" groups each run several worker stages
                # back to back, and a per-stage fraction would jump back to 0
                # when the next stage starts.
                lo, hi = GROUP_RANGES[key]
                fraction = (progress - lo) / max(0.1, hi - lo)
                node["fraction"] = round(max(0.0, min(1.0, fraction)) * 100, 1)
        if isinstance(entry, dict) and key == "separate":
            if job.get("separationFailed"):
                node["status"] = "warn"
                node["detail"] = "已回退整首混音"
            elif job.get("inputMode") == "stems":
                node["status"] = "skipped"
                node["detail"] = "使用上传贝斯轨"
            elif job.get("separate") is False:
                node["status"] = "skipped"
                node["detail"] = "未分轨"
        nodes.append(node)
    return nodes


def _public_job(job_id: str, data: dict[str, Any]) -> dict[str, Any]:
    now = _now()
    view = dict(data)
    status = str(view.get("status") or "queued")
    if status in ("queued", "running"):
        view["elapsed"] = round(now - float(view.get("createdAt") or now), 1)
    eta = _estimate_eta(view, now)
    view["id"] = job_id
    view["eta"] = round(eta, 1) if eta is not None else None
    view["logUrl"] = f"/api/jobs/{job_id}/log"
    view["stages"] = _public_stages(view)
    for key in (
        "pid",
        "stageStartedAt",
        "stageFraction",
        "stageHistory",
        "workerError",
        "_logBucket",
    ):
        view.pop(key, None)
    return view


def _load_job_from_disk(job_id: str) -> dict[str, Any] | None:
    path = _job_file(job_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - a corrupt job file is not fatal
        return None
    data.setdefault("id", job_id)
    with LOCK:
        JOBS[job_id] = data
    return data


def _pid_alive(pid: int) -> bool:
    # os.kill(pid, 0) is not a probe on Windows: CPython maps it to
    # TerminateProcess. psutil is bundled and portable.
    try:
        import psutil

        return psutil.pid_exists(pid)
    except Exception:  # noqa: BLE001
        pass
    if os.name == "nt":
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _is_worker_pid(pid: int) -> bool:
    try:
        import psutil

        cmdline = psutil.Process(pid).cmdline()
        return any("dettato_worker.py" in part for part in cmdline)
    except Exception:  # noqa: BLE001
        pass
    try:
        out = subprocess.run(
            ["ps", "-o", "command=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=2,
        ).stdout
        return "dettato_worker.py" in out
    except Exception:  # noqa: BLE001
        return False


def _terminate_active_workers() -> None:
    """Stop child workers promptly so a dev reload cannot leave an orphan Dettato."""
    if _TERMINATING.is_set():
        return
    _TERMINATING.set()
    with ACTIVE_LOCK:
        procs = list(ACTIVE_PROCS.values())
    for proc in procs:
        try:
            proc.terminate()
        except Exception:  # noqa: BLE001
            pass
    deadline = time.time() + 3.0
    for proc in procs:
        try:
            proc.wait(timeout=max(0.0, deadline - time.time()))
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
    _TERMINATING.clear()


def _install_signal_handlers() -> None:
    def _handler(signum: int, frame: Any) -> None:
        SHUTTING_DOWN.set()
        logger.info("received signal %s; stopping active workers", signum)
        _terminate_active_workers()
        previous = _PREV_SIGNAL_HANDLERS.get(signum)
        if callable(previous):
            previous(signum, frame)
        else:
            raise SystemExit(128 + signum)

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            _PREV_SIGNAL_HANDLERS[sig] = signal.getsignal(sig)
            signal.signal(sig, _handler)
        except Exception:  # noqa: BLE001 - not in the main thread
            pass


def _migrate_project_layout(project: Path, data: dict[str, Any]) -> bool:
    """Fold legacy per-project scratch files into job.json / cleaner layout."""
    changed = False
    legacy_layout = "stats" not in data
    stats_path = project / "bass.stats.json"
    if stats_path.is_file():
        if "stats" not in data:
            try:
                data["stats"] = json.loads(stats_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data["stats"] = {}
            changed = True
        if "stats" in data:
            try:
                job_path = project / "job.json"
                tmp = job_path.with_name(job_path.name + ".tmp")
                tmp.write_text(
                    json.dumps(data, ensure_ascii=False, indent=1),
                    encoding="utf-8",
                )
                os.replace(tmp, job_path)
            except OSError:
                changed = False
            else:
                try:
                    stats_path.unlink(missing_ok=True)
                except OSError:
                    pass
    dettato_dir = project / "dettato"
    if dettato_dir.exists() and (project / "bass.mid").is_file():
        shutil.rmtree(dettato_dir, ignore_errors=True)
    separation_file = project / "stems" / "separation.json"
    if separation_file.exists():
        try:
            separation_file.unlink(missing_ok=True)
        except OSError:
            pass
    if legacy_layout and "stats" in data:
        # Note editing is paused; drop the old edited copy once during the
        # layout migration. Future edits are not removed by this migration.
        edited = project / "bass.edited.gp"
        if edited.exists():
            try:
                edited.unlink(missing_ok=True)
            except OSError:
                pass
    return changed


def _recover_jobs() -> None:
    """Reload persisted jobs and turn interrupted runs into a visible state."""
    for path in sorted(PROJECTS.glob("*/job.json")):
        job_id = path.parent.name
        if not _valid_job_id(job_id):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        data["id"] = job_id
        migrated = _migrate_project_layout(path.parent, data)
        if data.get("status") in ("queued", "running"):
            pid = data.get("pid")
            if isinstance(pid, int) and _pid_alive(pid) and _is_worker_pid(pid):
                try:
                    os.kill(pid, signal.SIGTERM)
                    logger.info("job=%s stopped orphan worker pid=%s", job_id, pid)
                except Exception:  # noqa: BLE001
                    pass
            data.update(
                status="interrupted",
                stage="interrupted",
                stageLabel="已中断",
                message="服务重启，任务已中断",
                error="上次处理没有正常结束；可以查看日志后重新上传。",
                eta=None,
                updatedAt=_now(),
            )
            _abort_running_history(data)
            _cleanup_failed_outputs(path.parent)
            with LOCK:
                JOBS[job_id] = data
                _persist(job_id)
        else:
            with LOCK:
                JOBS[job_id] = data
                if migrated:
                    _persist(job_id)


# --------------------------------------------------------------------------- job log


class JobLog:
    def __init__(self, job_id: str):
        self.job_id = job_id
        self.path = _project_dir(job_id) / "job.log"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._fh = self.path.open("a", encoding="utf-8", buffering=1)

    def write(self, message: str, level: str = "INFO") -> None:
        line = (
            f"{time.strftime('%Y-%m-%d %H:%M:%S')} {level:<5} {message}\n"
        )
        with self._lock:
            self._fh.write(line)
            self._fh.flush()
        logger.info("job=%s %s", self.job_id, message)

    def close(self) -> None:
        with self._lock:
            try:
                self._fh.close()
            except Exception:  # noqa: BLE001
                pass


# --------------------------------------------------------------------------- subprocess


def _dettato_repo_cached(hub: Path, name: str) -> bool:
    """True only when a snapshot actually contains the model weights."""
    for snapshot in (hub / f"models--kobimusic--{name}").glob("snapshots/*"):
        if (snapshot / "model.safetensors").is_file():
            return True
    return False


def _demucs_cached(hub: Path, model: str) -> bool:
    """True when the requested Demucs bag and all its weights are on disk."""
    repo = hub / "models--adefossez--HTDemucs"
    for snapshot in repo.glob("snapshots/*"):
        spec = snapshot / f"{model}.yaml"
        if not spec.is_file():
            continue
        try:
            specs = re.findall(r"[0-9a-f]{8}", spec.read_text(encoding="utf-8"))
        except OSError:
            continue
        if specs and all((snapshot / f"{sig}.safetensors").is_file() for sig in specs):
            return True
    return False


def _worker_env(demucs_model: str | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env.update(component_manager.env())
    env.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    default_hf = (
        HOME_DIR / "models" / "huggingface"
        if HOME_DIR
        else ROOT / ".cache" / "huggingface"
    )
    env.setdefault("HF_HOME", str(default_hf))
    env["PYTHONUNBUFFERED"] = "1"
    env.setdefault("PYTHONUTF8", "1")

    # Resolve a relative HF_HOME against the repo root, not app/backend/.env's
    # parent process cwd.
    raw_hf_home = (env.get("HF_HOME") or "").strip()
    env["HF_HOME"] = raw_hf_home or str(default_hf)
    hf_home = Path(env["HF_HOME"]).expanduser()
    if not hf_home.is_absolute():
        hf_home = ROOT / hf_home
    env["HF_HOME"] = str(hf_home)

    # The Hub update check can take ~80 s on this network. Once all four weight
    # repos are cached, keep the worker offline so loading is instant. A fresh
    # machine still goes online and downloads them.
    hub = hf_home / "hub"
    names = ("dettato", "dettato-evidence", "dettato-grouper", "dettato-drums")
    dettato_cached = all(_dettato_repo_cached(hub, name) for name in names)
    # Only skip the Hub when the requested Demucs weights are cached too.
    # The bag can have several checkpoints, so a partial cache must stay online
    # until all of them are present, otherwise separation falls back to the mix.
    if dettato_cached and (demucs_model is None or _demucs_cached(hub, demucs_model)):
        env.setdefault("HF_HUB_OFFLINE", "1")
    return env


def _rss_mb(pid: int) -> float | None:
    try:
        import psutil

        return psutil.Process(pid).memory_info().rss / (1024 * 1024)
    except Exception:  # noqa: BLE001 - fall back to ps on dev machines
        pass
    try:
        out = subprocess.run(
            ["ps", "-o", "rss=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=2,
        ).stdout.strip()
        return int(out.split()[0]) / 1024.0 if out else None
    except Exception:  # noqa: BLE001
        return None


def _handle_progress(job_id: str, event: dict[str, Any], jlog: JobLog) -> None:
    kind = event.get("event")
    if kind == "audio":
        seconds = float(event.get("seconds") or 0.0)
        chunks = event.get("chunks")
        _set(job_id, audioSeconds=round(seconds, 1), audioChunks=chunks)
        jlog.write(f"audio: {seconds:.1f}s, {chunks} chunk(s)")
        return

    if kind == "stage":
        stage = str(event.get("stage") or "transcribe")
        fraction = float(event.get("fraction") or 0.0)
        detail = str(event.get("detail") or "")[:400]
        mem = event.get("mem_mb") or event.get("rss_mb")
        mps = event.get("mps_mb")
        with LOCK:
            job_now = JOBS.get(job_id, {})
            # A failed separation still consumed the 0-37% band; keep the
            # transcribe stages in their own band instead of jumping back.
            after_separate = bool(
                job_now.get("separation") or job_now.get("separationFailed")
            )
        progress = _overall_progress(stage, fraction, after_separate=after_separate)
        with LOCK:
            job = JOBS.get(job_id, {})
            bucket = int(progress // 10)
            changed = stage != job.get("stage") or bucket != job.get("_logBucket")
            peak = float(job.get("peakMemoryMB") or 0.0)
        if mem is not None:
            peak = max(peak, float(mem))
        _set(
            job_id,
            stage=stage,
            stageLabel=STAGE_LABELS.get(stage, stage),
            stageFraction=fraction,
            progress=progress,
            detail=detail,
            peakMemoryMB=round(peak, 1) if peak else None,
            mpsMemoryMB=round(float(mps), 1) if mps is not None else None,
            _logBucket=int(progress // 10),
        )
        if changed:
            jlog.write(f"[{progress:5.1f}%] {STAGE_LABELS.get(stage, stage)}: {detail}")
        return

    if kind == "error":
        message = str(event.get("message") or "worker failed")
        _set(job_id, workerError=message)
        jlog.write(f"worker error: {message}", "ERROR")
        return

    if kind == "done":
        jlog.write(
            "worker done: "
            + json.dumps(
                {k: event.get(k) for k in ("seconds", "tracks", "notes", "chunks")},
                ensure_ascii=False,
            )
        )


def _run_stream(
    job_id: str,
    cmd: list[str],
    cwd: Path,
    jlog: JobLog,
    *,
    timeout: int = 7200,
    env: dict[str, str] | None = None,
) -> None:
    """Run a child process, stream its output into the job log, and track progress."""
    _raise_if_cancelled(job_id)
    env = dict(env or _worker_env())
    jlog.write("$ " + " ".join(cmd))
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        bufsize=1,
        **_no_window(),
    )
    with ACTIVE_LOCK:
        ACTIVE_PROCS[job_id] = proc
    with LOCK:
        if job_id in JOBS:
            JOBS[job_id]["pid"] = proc.pid
            _persist(job_id)

    timed_out = threading.Event()
    stop_watch = threading.Event()

    def _kill_on_timeout() -> None:
        timed_out.set()
        jlog.write(f"timeout after {timeout}s; terminating pid {proc.pid}", "ERROR")
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass

    def _watch_memory() -> None:
        while not stop_watch.wait(1.5):
            if proc.poll() is not None:
                return
            rss = _rss_mb(proc.pid)
            if rss is None:
                continue
            with LOCK:
                job = JOBS.get(job_id)
                if job:
                    peak = max(float(job.get("peakMemoryMB") or 0.0), rss)
                    job["peakMemoryMB"] = round(peak, 1)
            if rss > MAX_WORKER_MB:
                msg = (
                    f"内存占用过高（{rss:.0f} MB，上限 {MAX_WORKER_MB} MB），已中止任务。"
                    "可以关闭其他应用、换小一点的模型，或调小 XBASS_CHUNK_SECONDS 后重试。"
                )
                jlog.write(msg, "ERROR")
                with LOCK:
                    if job_id in JOBS:
                        JOBS[job_id]["workerError"] = msg
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
                return

    timer = threading.Timer(timeout, _kill_on_timeout)
    timer.daemon = True
    timer.start()
    watcher = threading.Thread(target=_watch_memory, daemon=True)
    watcher.start()

    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.rstrip("\n")
            if line.startswith(PROGRESS_PREFIX):
                try:
                    event = json.loads(line[len(PROGRESS_PREFIX) :])
                except json.JSONDecodeError:
                    jlog.write(line)
                    continue
                _handle_progress(job_id, event, jlog)
            else:
                jlog.write(line)
        returncode = proc.wait()
    finally:
        timer.cancel()
        stop_watch.set()
        watcher.join(timeout=2)
        with ACTIVE_LOCK:
            ACTIVE_PROCS.pop(job_id, None)
        with LOCK:
            if job_id in JOBS:
                JOBS[job_id].pop("pid", None)
                _persist(job_id)

    if timed_out.is_set():
        raise RuntimeError(f"处理超时（{timeout}s）")
    _raise_if_cancelled(job_id)
    if returncode != 0:
        with LOCK:
            worker_error = JOBS.get(job_id, {}).get("workerError")
        if worker_error:
            raise RuntimeError(str(worker_error))
        raise RuntimeError(f"命令失败（exit {returncode}）：{' '.join(cmd)}")


# --------------------------------------------------------------------------- stems


STEM_LABELS: dict[str, str] = {
    "bass": "贝斯",
    "drums": "鼓",
    "vocals": "人声",
    "other": "其他",
}
STEM_ORDER = ("bass", "drums", "vocals", "other")
AUDIO_MEDIA_TYPES = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".m4b": "audio/mp4",
    ".mp4": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".webm": "audio/webm",
    ".mka": "audio/x-matroska",
    ".mkv": "audio/x-matroska",
    ".wma": "audio/x-ms-wma",
    ".amr": "audio/amr",
    ".ape": "audio/x-ape",
    ".wv": "audio/x-wavpack",
    ".aiff": "audio/aiff",
    ".aif": "audio/aiff",
}


def _stem_path(stems_dir: Path, name: str) -> Path | None:
    if name not in STEM_LABELS:
        return None
    for path in sorted(stems_dir.glob(f"{name}.*")):
        if path.is_file() and path.suffix.lower() != ".json":
            return path
    return None


def _stems_list(stems_dir: Path) -> list[dict[str, Any]]:
    stems: list[dict[str, Any]] = []
    for name in STEM_ORDER:
        path = _stem_path(stems_dir, name)
        if path is None:
            continue
        stems.append(
            {
                "name": name,
                "label": STEM_LABELS[name],
                "ext": path.suffix.lstrip(".").lower(),
                "bytes": path.stat().st_size,
                "lossless": path.suffix.lower() in {".wav", ".flac", ".aiff", ".aif"},
            }
        )
    return stems


def _key_id_from_token(token: str) -> str:
    """alphaTex ``\ks`` token -> frontend key id (``C`` / ``Am`` / ``Bbm``)."""
    low = token.strip().lower()
    if low.endswith("minor"):
        root, minor = low[:-5], True
    elif low.endswith("major"):
        root, minor = low[:-5], False
    else:
        root, minor = low, False
    display = root[:1].upper() + root[1:]
    return f"{display}m" if minor else display


def _key_label(key_id: str | None) -> str:
    if not key_id:
        return ""
    if key_id.endswith("m") and len(key_id) > 1:
        return f"{key_id[:-1]} 小调"
    return f"{key_id} 大调"


# libsndfile (used by Demucs and Beat This!) cannot decode these containers.
# Phone recordings are usually m4a/aac, so transcode them once up front and use
# the WAV for analysis; the decoded copy is removed when the job ends.
# MP3 is listed too: its libsndfile decoder (mpg123) returns SFE_INTERNAL on
# damaged frames (and can abort the worker), while Demucs has no reader fallback.
_TRANSCODE_SUFFIXES = {
    ".mp3",
    ".m4a",
    ".m4b",
    ".mp4",
    ".aac",
    ".wma",
    ".amr",
    ".ape",
    ".wv",
    # yt-dlp's default audio pick is webm/opus, and agents download songs with
    # it.  libsndfile cannot read these containers either, so transcode them.
    ".webm",
    ".opus",
    ".oga",
    ".mka",
    ".mkv",
}


def _cleanup_failed_outputs(project: Path) -> None:
    """Remove partial/intermediate outputs from a cancelled or failed job."""
    for name in (
        "analysis.wav",
        "bass.mid",
        "bass.alphatex",
        "bass.stats.json",
        "bass.gp",
        "tempo.json",
    ):
        try:
            (project / name).unlink(missing_ok=True)
        except OSError:
            pass
    for name in ("stems", "dettato"):
        try:
            shutil.rmtree(project / name, ignore_errors=True)
        except OSError:
            pass


def _prepare_analysis_audio(
    audio: Path, project: Path, jlog, job_id: str | None = None
) -> Path:
    """Return a libsndfile-readable file for separation and tempo detection."""
    if audio.suffix.lower() not in _TRANSCODE_SUFFIXES:
        return audio
    # FFMPEG already covers XBASS_FFMPEG and the component-managed binary in
    # XBASS_HOME/bin, which is where packaged builds put it.  shutil.which()
    # alone only sees the system PATH, so webm/opus uploads failed with
    # "format not recognised" on machines without a global ffmpeg.
    ffmpeg = FFMPEG or shutil.which("ffmpeg")
    if not ffmpeg:
        message = (
            f"无法解码音频 {audio.name}：未找到 ffmpeg。"
            "源码环境请重新运行 scripts/setup.sh（安装 imageio-ffmpeg）或安装 ffmpeg；"
            "打包版请完成首次启动的组件安装。"
        )
        jlog.write(f"audio: {message}", "ERROR")
        raise RuntimeError(message)
    out = project / "analysis.wav"
    proc: subprocess.Popen[str] | None = None
    # Drain stderr into a real file instead of a PIPE: a damaged input can
    # emit more diagnostics than the OS pipe buffer holds, which would block
    # ffmpeg until the timeout while we only poll the process.
    err_file = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
    try:
        jlog.write(f"audio: decoding {audio.name} -> {out.name} (ffmpeg)")
        proc = subprocess.Popen(
            [
                ffmpeg,
                "-v",
                "error",
                "-y",
                "-i",
                str(audio),
                "-vn",
                "-c:a",
                "pcm_s16le",
                str(out),
            ],
            stdout=subprocess.DEVNULL,
            stderr=err_file,
            **_no_window(),
        )
        if job_id:
            with ACTIVE_LOCK:
                ACTIVE_PROCS[job_id] = proc
        deadline = time.monotonic() + 1800.0
        while proc.poll() is None:
            if job_id:
                _raise_if_cancelled(job_id)
            if time.monotonic() > deadline:
                proc.kill()
                proc.wait(timeout=5)
                raise subprocess.TimeoutExpired(proc.args, 1800)
            time.sleep(0.1)
        if proc.returncode != 0:
            err_file.seek(0)
            stderr = err_file.read().strip()
            tail = stderr[-1000:] if stderr else ""
            detail = f"ffmpeg exit {proc.returncode}" + (f": {tail}" if tail else "")
            raise RuntimeError(
                f"无法用 ffmpeg 解码 {audio.name}（{detail}）。"
                "文件可能损坏或不完整，请换一份音频或重新转码后再上传。"
            )
    except JobCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - fail clearly instead of feeding bad audio
        message = str(exc)
        if not message.startswith("无法用 ffmpeg 解码"):
            if isinstance(exc, subprocess.TimeoutExpired):
                message = f"ffmpeg 解码 {audio.name} 超时（1800s）"
            else:
                message = f"音频转码失败（{audio.name}）：{exc}"
        jlog.write(f"audio: {message}", "ERROR")
        try:
            out.unlink(missing_ok=True)
        except OSError:
            pass
        raise RuntimeError(message) from exc
    finally:
        if proc is not None:
            if proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(timeout=5)
                except Exception:  # noqa: BLE001
                    pass
            if job_id:
                with ACTIVE_LOCK:
                    if ACTIVE_PROCS.get(job_id) is proc:
                        ACTIVE_PROCS.pop(job_id, None)
        err_file.close()
    if not out.is_file() or out.stat().st_size == 0:
        message = f"ffmpeg 解码 {audio.name} 后没有生成有效的 WAV，文件可能损坏"
        jlog.write(f"audio: {message}", "ERROR")
        try:
            out.unlink(missing_ok=True)
        except OSError:
            pass
        raise RuntimeError(message)
    return out


def _reveal_in_file_manager(path: Path) -> None:
    """Open the local file manager at path, selecting files where supported."""
    target = path.resolve()
    system = platform.system()
    if system == "Darwin":
        # LaunchServices can fail to resolve the name "Finder" in background
        # processes, so try its bundle id, its absolute app path, and plain
        # `open` (default folder handler) in order.
        reveal_args = ["-R", str(target)] if target.is_file() else [str(target)]
        candidates: list[tuple[str, list[str]]] = []
        # A background backend may live in a different launchd bootstrap
        # session than the logged-in GUI, where LaunchServices cannot resolve
        # Finder/apps. Running `open` inside Finder's own bootstrap namespace
        # (bsexec) restores normal GUI opening.
        finder_pid: str | None = None
        # `pgrep` relies on sysmond and can fail in restricted/sandboxed
        # sessions, so fall back to `ps` which reads the process table directly.
        try:
            pgrep = subprocess.run(
                ["/usr/bin/pgrep", "-x", "Finder"],
                capture_output=True,
                text=True,
                timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired):
            pgrep = None
        if pgrep is not None and pgrep.returncode == 0 and pgrep.stdout.split():
            finder_pid = pgrep.stdout.split()[0]
        if not finder_pid:
            try:
                ps_proc = subprocess.run(
                    ["/bin/ps", "-axo", "pid=,comm="],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
            except (OSError, subprocess.TimeoutExpired):
                ps_proc = None
            if ps_proc is not None and ps_proc.returncode == 0:
                for line in ps_proc.stdout.splitlines():
                    parts = line.strip().split(None, 1)
                    if (
                        len(parts) == 2
                        and parts[1].rstrip().endswith(
                            "/Finder.app/Contents/MacOS/Finder"
                        )
                    ):
                        finder_pid = parts[0]
                        break
        if finder_pid:
            candidates.append(
                (
                    "launchctl bsexec open",
                    [
                        "/bin/launchctl",
                        "bsexec",
                        finder_pid,
                        "/usr/bin/open",
                        "-b",
                        "com.apple.finder",
                        *reveal_args,
                    ],
                )
            )
        candidates.extend(
            [
                (
                    "open -b com.apple.finder",
                    ["/usr/bin/open", "-b", "com.apple.finder", *reveal_args],
                ),
                (
                    "open -a Finder.app",
                    [
                        "/usr/bin/open",
                        "-a",
                        "/System/Library/CoreServices/Finder.app",
                        *reveal_args,
                    ],
                ),
                ("open", ["/usr/bin/open", *reveal_args]),
            ]
        )
        failures: list[str] = []
        for label, args in candidates:
            try:
                proc = subprocess.run(
                    args, capture_output=True, text=True, timeout=15
                )
            except subprocess.TimeoutExpired:
                failures.append(f"{label}: timed out")
                continue
            except OSError as exc:
                failures.append(f"{label}: {exc}")
                continue
            if proc.returncode == 0:
                return
            detail = (proc.stderr or proc.stdout or "").strip()
            failures.append(f"{label}: {detail or f'exit {proc.returncode}'}")
        # LaunchServices by name/bundle id can be unavailable to a background
        # backend process; targeting the Finder.app path via AppleScript is
        # resolved directly and works in that case.
        opener = "reveal" if target.is_file() else "open"
        script = (
            "on run argv\n"
            'tell application "/System/Library/CoreServices/Finder.app"\n'
            "activate\n"
            f"{opener} (POSIX file (item 1 of argv))\n"
            "end tell\n"
            "end run"
        )
        try:
            fallback = subprocess.run(
                ["/usr/bin/osascript", "-e", script, str(target)],
                capture_output=True,
                text=True,
                timeout=15,
            )
        except subprocess.TimeoutExpired:
            failures.append("osascript: timed out")
        except OSError as exc:
            failures.append(f"osascript: {exc}")
        else:
            if fallback.returncode == 0:
                return
            detail = (fallback.stderr or fallback.stdout or "").strip()
            failures.append(f"osascript: {detail or f'exit {fallback.returncode}'}")
        details = "; ".join(failures)
        if len(details) > 600:
            details = details[:600] + "…"
        raise OSError(
            f"无法在 Finder 中打开 {target}。"
            "当前后端可能运行在没有 macOS 图形会话的环境中"
            "（例如 OpenCode 内置终端或后台服务）；"
            "请从系统“终端”或 XBass 应用启动后重试，或手动打开该路径。"
            f"（尝试详情：{details}）"
        )
    if system == "Windows":
        args = ["explorer", str(target)]
        if target.is_file():
            args = ["explorer", f"/select,{target}"]
        subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=False,
            **_no_window(),
        )
        return
    target_dir = target if target.is_dir() else target.parent
    try:
        proc = subprocess.run(
            ["xdg-open", str(target_dir)],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.TimeoutExpired as exc:
        raise OSError("xdg-open timed out") from exc
    if proc.returncode != 0:
        detail = (
            (proc.stderr or proc.stdout or "").strip()
            or f"xdg-open exited with {proc.returncode}"
        )
        raise OSError(detail)


# --------------------------------------------------------------------------- job runner


def run_job(
    job_id: str,
    audio: Path,
    title: str,
    key: str | None = None,
    separate: bool | None = None,
    artist: str | None = None,
    source_url: str | None = None,
    tuning: str = "4",
) -> None:
    project = _project_dir(job_id)
    project.mkdir(parents=True, exist_ok=True)
    jlog = JobLog(job_id)
    started = _now()
    separate = SEPARATE_DEFAULT if separate is None else bool(separate)
    model = SEPARATE_MODEL_DEFAULT
    artist = (artist or "").strip() or None
    source_url = (source_url or "").strip() or None
    try:
        # A cancel can land between the upload response and this background
        # task starting; do not clear the flag or that request would be lost.
        _raise_if_cancelled(job_id)
        jlog.write(f"queued: {audio.name} ({audio.stat().st_size} bytes)")
        _set(
            job_id,
            status="queued",
            stage="queued",
            stageLabel="排队中",
            progress=0,
            message="排队中（同一时间只处理一个任务）",
            startedAt=started,
            artist=artist,
            sourceUrl=source_url,
        )

        with JOB_SEMAPHORE:
            # A cancel request that arrived while this job was queued must win
            # over starting the heavy workers.
            _raise_if_cancelled(job_id)
            if SHUTTING_DOWN.is_set():
                jlog.write("interrupted before start (server shutting down)", "WARNING")
                _set(
                    job_id,
                    status="interrupted",
                    stage="interrupted",
                    stageLabel="已中断",
                    message="服务已停止，任务中断",
                    error="服务停止/重启导致任务中断；重新上传即可。",
                    elapsed=round(_now() - started, 1),
                    eta=None,
                )
                return
            _set(
                job_id,
                status="running",
                stage="separate",
                stageLabel=STAGE_LABELS["separate"],
                progress=4,
                message="开始处理",
                startedAt=_now(),
            )
            jlog.write("worker slot acquired")
            _set(
                job_id,
                separate=separate,
                separateModel=model,
            )

            # m4a/aac uploads cannot be decoded by libsndfile, which Demucs and
            # Beat This! use. Transcode once for analysis; the original upload
            # remains under data/input.
            source_audio = audio
            analysis_audio = _prepare_analysis_audio(source_audio, project, jlog, job_id)

            # Separation runs before transcription: Dettato only hears the bass
            # stem, which removes drums/guitar bleed from the note decisions.
            # BPM detection uses the original mix.
            bass_audio = analysis_audio
            bpm_audio = analysis_audio
            bass_only = False
            if separate:
                stems_dir = project / "stems"
                _set(
                    job_id,
                    stage="separate",
                    stageLabel=STAGE_LABELS["separate"],
                    progress=7,
                    detail=f"分离音轨（Demucs · {model}）",
                )
                jlog.write(f"stage: 分轨（Demucs {model}，{SEPARATE_DEVICE}）")
                try:
                    _run_stream(
                        job_id,
                        [
                            str(PYTHON),
                            str(SEPARATOR),
                            str(analysis_audio),
                            "--out",
                            str(stems_dir),
                            "--model",
                            model,
                            "--device",
                            SEPARATE_DEVICE,
                            "--max-rss-mb",
                            str(MAX_WORKER_MB),
                        ],
                        cwd=ROOT,
                        jlog=jlog,
                        timeout=int(os.environ.get("XBASS_SEPARATE_TIMEOUT", "1800")),
                        env=_worker_env(model),
                    )
                    separation_file = stems_dir / "separation.json"
                    summary = json.loads(
                        separation_file.read_text(encoding="utf-8")
                    )
                    # The metadata is persisted in job.json; keep only the
                    # audio files in the finished project directory.
                    separation_file.unlink(missing_ok=True)
                    stem_bass = stems_dir / "bass.wav"
                    if not stem_bass.is_file():
                        raise RuntimeError("分轨没有产出 bass.wav")
                    bass_audio = stem_bass
                    bass_only = True
                    stems = _stems_list(stems_dir)
                    _set(
                        job_id,
                        separation=summary,
                        stems=stems,
                        separationFailed=None,
                        detail=(
                            f"分轨完成 · {summary.get('device')} · "
                            f"{summary.get('elapsed')}s"
                        ),
                    )
                    jlog.write(
                        "stems: "
                        + ", ".join(f"{s['name']}={s['bytes'] // 1024}KB" for s in stems)
                    )
                except JobCancelled:
                    raise
                except Exception as exc:  # noqa: BLE001 - fallback is intentional
                    message = f"{type(exc).__name__}: {exc}"
                    if not SEPARATE_FALLBACK:
                        raise
                    jlog.write(
                        f"separation failed ({message}); transcribing the full mix", "WARNING"
                    )
                    shutil.rmtree(stems_dir, ignore_errors=True)
                    _set(
                        job_id,
                        separationFailed=message[-1000:],
                        stems=None,
                        detail="分轨失败，已回退整首混音转录",
                    )
                    _mark_stage(
                        job_id,
                        "separate",
                        "warn",
                        detail="已回退整首混音",
                    )

            _raise_if_cancelled(job_id)
            jlog.write(
                "stage: 转录（Dettato，长音频自动分段，"
                + ("仅贝斯轨" if bass_only else "整首混音")
                + "）"
            )

            out_dir = project / "dettato"
            worker_cmd = [
                str(PYTHON),
                str(WORKER),
                str(bass_audio),
                "--out",
                str(out_dir),
                "--device",
                DEVICE,
                "--max-rss-mb",
                str(MAX_WORKER_MB),
                "--mode",
                "bass" if bass_only else "auto",
            ]
            _run_stream(
                job_id,
                worker_cmd,
                cwd=ROOT,
                jlog=jlog,
                timeout=int(os.environ.get("XBASS_JOB_TIMEOUT", "7200")),
            )

            mids = sorted(out_dir.glob("*.mid"))
            if not mids:
                raise RuntimeError(f"没有生成 MIDI：{out_dir}")
            _raise_if_cancelled(job_id)
            worker_midi = mids[0]
            midi = project / "bass.mid"
            shutil.copyfile(worker_midi, midi)
            jlog.write(f"MIDI: {worker_midi} -> {midi}")
            # Worker output directory is scratch space; the project only keeps
            # the canonical bass.mid copy.
            shutil.rmtree(out_dir, ignore_errors=True)

            # Detect the real tempo from the original recording. This is local
            # (Beat This!) and must not fail the whole transcription: a failed
            # detection falls back to the tempo stored in the MIDI file.
            bpm_source_label = "原曲"
            _set(
                job_id,
                stage="beat",
                stageLabel=STAGE_LABELS["beat"],
                progress=90,
                detail=f"分析{bpm_source_label}节拍（Beat This!）",
            )
            jlog.write(f"stage: 检测 BPM&拍号（Beat This!，{bpm_source_label}）")
            tempo_file = project / "tempo.json"
            bpm: float | None = None
            time_sig = "4/4"
            try:
                _run_stream(
                    job_id,
                    [
                        str(PYTHON),
                        str(ROOT / "scripts" / "detect_tempo.py"),
                        str(bpm_audio),
                        "-o",
                        str(tempo_file),
                        "--device",
                        DEVICE,
                    ],
                    cwd=ROOT,
                    jlog=jlog,
                    timeout=int(os.environ.get("XBASS_BEAT_TIMEOUT", "900")),
                )
                tempo = json.loads(tempo_file.read_text(encoding="utf-8"))
                bpm = float(tempo["bpm"])
                time_sig = str(tempo.get("timeSignature") or "4/4")
                meter_conf = tempo.get("meterConfidence")
                _set(
                    job_id,
                    bpm=round(bpm, 2),
                    timeSignature=time_sig,
                    bpmSource="beat_this",
                    detail=f"检测到 {int(bpm + 0.5)} BPM · {time_sig}",
                )
                jlog.write(
                    f"tempo: {bpm:.2f} BPM · {time_sig}"
                    + (f" (confidence {meter_conf})" if meter_conf is not None else "")
                    + f" ({tempo.get('beatCount')} beats)"
                )
            except JobCancelled:
                raise
            except Exception as exc:  # noqa: BLE001 - tempo is best-effort
                jlog.write(f"tempo detection failed: {exc!r}; using MIDI tempo", "WARNING")
                _set(
                    job_id,
                    bpmSource="midi",
                    timeSignature="4/4",
                    detail="测速失败，回退到 MIDI 中的 120 BPM · 4/4",
                )
                _mark_stage(
                    job_id,
                    "beat",
                    "skipped",
                    detail="测速失败，回退 120 BPM · 4/4",
                )

            _set(
                job_id,
                stage="midi",
                stageLabel=STAGE_LABELS["midi"],
                progress=93,
                detail="贝斯指法转换",
            )
            jlog.write("stage: MIDI → alphaTex（贝斯指法）")
            tex = project / "bass.alphatex"
            stats_file = project / "bass.stats.json"
            stats_file.unlink(missing_ok=True)
            tex_cmd = [
                str(PYTHON),
                str(ROOT / "scripts" / "midi_to_alphatex.py"),
                str(midi),
                "-o",
                str(tex),
                "--track",
                "electric bass",
                "--title",
                title,
                "--artist",
                artist or "",
                "--stats-json",
                str(stats_file),
                "--tuning",
                tuning,
            ]
            if bpm:
                tex_cmd += ["--bpm", f"{bpm:.4f}"]
            if tempo_file.is_file():
                # Beat/downbeat timestamps let the converter put bar lines on
                # the recording's downbeats instead of an arbitrary t=0 grid.
                tex_cmd += ["--tempo-json", str(tempo_file)]
            if bass_only and bass_audio.is_file():
                # The isolated bass stem's pitch contour separates real
                # slide-ins/slide-outs from plain contiguous notes.
                tex_cmd += ["--audio", str(bass_audio)]
            if key:
                tex_cmd += ["--key", key]
            _run_stream(job_id, tex_cmd, cwd=ROOT, jlog=jlog)

            # Machine-readable conversion summary: note/bar counts and how many
            # notes were dropped by transposition.  Agents use this to tell a
            # real transcription from an empty or half-broken one.
            stats: dict[str, Any] = {}
            try:
                stats = json.loads(stats_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                stats = {}
            finally:
                # Stats live inside job.json from now on.
                stats_file.unlink(missing_ok=True)
            if stats:
                jlog.write(
                    "stats: "
                    + json.dumps(
                        {
                            k: stats.get(k)
                            for k in (
                        "notes",
                        "bars",
                        "droppedNotes",
                        "key",
                        "bpm",
                        "timeSignature",
                    )
                        },
                        ensure_ascii=False,
                    )
                )

            # The key is decided inside the converter (the requested one, or
            # the detected original when the UI left it on "auto"). Read it
            # back so the frontend can show and transpose from the real key.
            score_key: str | None = None
            try:
                tex_text = tex.read_text(encoding="utf-8")
                match = re.search(
                    r"\\ks\s+([A-Ga-g](?:#|b)?(?:major|minor)?)", tex_text
                )
                if match:
                    score_key = _key_id_from_token(match.group(1))
                    _set(job_id, key=score_key)
                    jlog.write(f"key: {score_key} ({_key_label(score_key)})")
            except OSError:
                pass

            _set(
                job_id,
                stage="alphatex",
                stageLabel=STAGE_LABELS["alphatex"],
                progress=96,
                detail="生成 Guitar Pro 7 文件",
            )
            jlog.write("stage: alphaTex → Guitar Pro 7")
            gp = project / "bass.gp"
            _set(
                job_id,
                stage="gp7",
                stageLabel=STAGE_LABELS["gp7"],
                progress=98,
                detail="写入 .gp 文件",
            )
            _run_stream(
                job_id,
                [
                    NODE,
                    str(ROOT / "app" / "web" / "scripts" / "alphatex-to-gp7.mjs"),
                    str(tex),
                    str(gp),
                ],
                cwd=ROOT / "app" / "web",
                jlog=jlog,
            )

            _raise_if_cancelled(job_id)
            elapsed = round(_now() - started, 1)
            _set(
                job_id,
                status="done",
                stage="done",
                stageLabel="完成",
                progress=100,
                message="完成",
                detail=(
                    f"用时 {elapsed}s"
                    + (f" · {int(bpm + 0.5)} BPM · {time_sig}" if bpm else "")
                    + (f" · {_key_label(score_key)}" if score_key else "")
                ),
                elapsed=elapsed,
                eta=0,
                stats=stats,
                result={
                    "title": title,
                    "artist": artist,
                    "gp": f"/api/projects/{job_id}/gp",
                    "alphatex": f"/api/projects/{job_id}/alphatex",
                    "midi": f"/api/projects/{job_id}/midi",
                    "bpm": round(bpm, 2) if bpm else stats.get("bpm"),
                    "timeSignature": stats.get("timeSignature") or time_sig,
                    "key": score_key or stats.get("key"),
                    "notes": stats.get("notes"),
                    "bars": stats.get("bars"),
                    "droppedNotes": stats.get("droppedNotes"),
                    "pitchLow": stats.get("pitchLow"),
                    "pitchHigh": stats.get("pitchHigh"),
                    "pitchLowName": stats.get("pitchLowName"),
                    "pitchHighName": stats.get("pitchHighName"),
                    "tuning": stats.get("tuning") or tuning,
                    "transposeSemitones": stats.get("transposeSemitones"),
                    "sourceKey": stats.get("sourceKey"),
                    "sourceKeyMode": stats.get("sourceKeyMode"),
                    "keyMode": stats.get("keyMode"),
                },
            )
            jlog.write(f"done in {elapsed}s")
    except JobCancelled:
        elapsed = round(_now() - started, 1)
        _cleanup_failed_outputs(project)
        jlog.write("cancelled by user", "WARNING")
        logger.info("job=%s cancelled", job_id)
        _set(
            job_id,
            status="cancelled",
            stage="cancelled",
            stageLabel="已取消",
            message="已取消",
            detail="用户取消",
            error=None,
            elapsed=elapsed,
            eta=None,
            cancelRequested=True,
        )
    except Exception as exc:  # noqa: BLE001 - job boundary
        elapsed = round(_now() - started, 1)
        _cleanup_failed_outputs(project)
        if SHUTTING_DOWN.is_set():
            logger.info("job=%s interrupted by shutdown", job_id)
            jlog.write(f"INTERRUPTED {exc!r}", "WARNING")
            _set(
                job_id,
                status="interrupted",
                stage="interrupted",
                stageLabel="已中断",
                message="服务已停止，任务中断",
                error="服务停止/重启导致任务中断；重新上传即可。",
                elapsed=elapsed,
                eta=None,
            )
        else:
            logger.exception("job=%s failed", job_id)
            jlog.write(f"ERROR {exc!r}", "ERROR")
            jlog.write(traceback.format_exc(), "ERROR")
            _set(
                job_id,
                status="error",
                stage="error",
                stageLabel="失败",
                message="失败",
                error=str(exc)[-4000:],
                elapsed=elapsed,
                eta=0,
            )
    finally:
        # Decoded copies are only needed while the job runs. The original
        # upload remains under data/input.
        try:
            (project / "analysis.wav").unlink(missing_ok=True)
        except OSError:
            pass
        jlog.close()
        with ACTIVE_LOCK:
            CANCEL_EVENTS.pop(job_id, None)
        with LOCK:
            if job_id in JOBS:
                JOBS[job_id].pop("pid", None)
                _persist(job_id)


# --------------------------------------------------------------------------- lifecycle


@app.on_event("startup")
def _startup() -> None:
    _install_signal_handlers()
    _recover_jobs()
    logger.info(
        "XBass API ready: version=%s device=%s max_worker_mb=%s ffmpeg=%s home=%s",
        APP_VERSION,
        DEVICE,
        MAX_WORKER_MB,
        FFMPEG or "-",
        ROOT,
    )


@app.on_event("shutdown")
def _shutdown() -> None:
    SHUTTING_DOWN.set()
    _terminate_active_workers()
    with LOCK:
        for job_id, job in JOBS.items():
            if job.get("status") in ("queued", "running"):
                job.update(
                    status="interrupted",
                    stage="interrupted",
                    stageLabel="已中断",
                    message="服务已停止，任务中断",
                    error="服务停止/重启导致任务中断；重新上传即可。",
                    eta=None,
                    updatedAt=_now(),
                )
                _abort_running_history(job)
                _persist(job_id)


# --------------------------------------------------------------------------- endpoints


@app.get("/health")
@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "service": "xbass",
        # Stable contract version for external clients (the MCP server).  Bump
        # it when a response shape they rely on changes; ``version`` stays the
        # human-facing app version.
        "apiVersion": API_VERSION,
        # Identity for the launcher: an already-running backend may belong to an
        # older copy of the app on the same port.  Without this the new build
        # silently reused the old process and looked like "the update did
        # nothing"; ``home`` in particular tells us whether it shares user data.
        "version": APP_VERSION,
        "root": str(ROOT),
        "home": str(HOME_DIR) if HOME_DIR else "",
        "dataDir": str(DATA_ROOT),
        "logsDir": str(LOGS),
        "pid": os.getpid(),
        "packaged": component_manager.packaged_mode(),
        "os": platform.system(),
        "device": DEVICE,
        "dettato": (
            DETTATO.exists()
            or _module_exists("dettato")
            or component_manager.python_component_ready()
        ),
        "node": NODE,
        "web": (WEB_DIST / "index.html").is_file(),
        "maxWorkerMB": MAX_WORKER_MB,
        "maxUploadMB": MAX_UPLOAD_MB,
        "setup": SETUP_STATE["phase"],
        "setupReady": component_manager.ready(),
    }


# --------------------------------------------------------------------------- icon cache


_ICON_REFRESH_LOCK = threading.Lock()
_LSREGISTER = (
    "/System/Library/Frameworks/CoreServices.framework/Frameworks/"
    "LaunchServices.framework/Support/lsregister"
)


def _mac_icon_bundle() -> Path | None:
    if platform.system() != "Darwin" or not component_manager.packaged_mode():
        return None
    if ROOT.name != "Resources" or ROOT.parent.name != "Contents":
        return None
    bundle = ROOT.parent.parent
    return bundle if bundle.suffix == ".app" else None


def _run_icon_refresh_cmd(cmd: list[str], timeout: float = 10.0) -> None:
    try:
        subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
            **_no_window(),
        )
    except Exception:  # noqa: BLE001 - best effort cache refresh
        pass


def _remove_cache_path(path: Path) -> None:
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    except OSError:
        pass


def _darwin_user_cache_dir() -> Path | None:
    try:
        out = subprocess.run(
            ["/usr/bin/getconf", "DARWIN_USER_CACHE_DIR"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            **_no_window(),
        )
        if out.returncode == 0 and out.stdout.strip():
            path = Path(out.stdout.strip())
            if path.is_dir():
                return path
    except Exception:  # noqa: BLE001
        pass
    return None


@app.post("/api/system/refresh-icon-cache")
def refresh_icon_cache() -> dict[str, Any]:
    """User-triggered macOS icon cache refresh (About > refresh icon button).

    Deliberately never touches the .app bundle itself (no utime/touch): doing
    that now triggers macOS App Management permission prompts. Only cache
    files and cache/Dock processes are refreshed.
    """
    if platform.system() != "Darwin":
        raise HTTPException(400, "仅 macOS 支持刷新图标缓存")
    # Dev mode has no enclosing .app bundle; still allow clearing caches so the
    # About-page button can be verified on the local dev server.
    bundle = _mac_icon_bundle()
    if not _ICON_REFRESH_LOCK.acquire(blocking=False):
        raise HTTPException(409, "正在刷新图标缓存，请稍候")
    try:
        if bundle is not None and Path(_LSREGISTER).is_file():
            _run_icon_refresh_cmd([_LSREGISTER, "-f", str(bundle)])
        _run_icon_refresh_cmd(
            ["/usr/bin/notifyutil", "-p", "com.apple.iconservicesd.clearCache.immediately"],
            timeout=5.0,
        )
        time.sleep(0.3)
        _run_icon_refresh_cmd(["/usr/bin/killall", "iconservicesagent"])
        _remove_cache_path(
            Path.home() / "Library" / "Caches" / "com.apple.iconservices.store"
        )
        cache_dir = _darwin_user_cache_dir()
        if cache_dir is not None:
            for name in (
                "com.apple.dock.iconcache",
                "com.apple.iconservices",
                "com.apple.iconservicesagent",
            ):
                _remove_cache_path(cache_dir / name)
        _run_icon_refresh_cmd(["/usr/bin/killall", "iconservicesagent"])
        _run_icon_refresh_cmd(["/usr/bin/killall", "Dock"])
        logger.info("icon cache refreshed by user request (bundle=%s)", bundle or "dev")
        return {"ok": True, "bundle": str(bundle) if bundle else ""}
    finally:
        _ICON_REFRESH_LOCK.release()


# --------------------------------------------------------------------------- setup
#
# Slim releases ship only the Python runtime and the web UI.  Torch, the
# models, Node and ffmpeg are installed into XBASS_HOME on first launch by
# ``scripts/components.py``; these endpoints let the browser drive that flow.


SETUP_STATE: dict[str, Any] = {
    "running": False,
    "phase": "check",
    "progress": 0,
    "detail": "",
    "error": None,
    "profile": None,
    "startedAt": None,
    "finishedAt": None,
    "bytes": 0,
    "totalBytes": 0,
    "speed": 0,
}
_SETUP_LOCK = threading.Lock()
_SETUP_CANCEL = threading.Event()
_SETUP_THREAD: threading.Thread | None = None
_SETUP_LINES: deque[str] = deque(maxlen=400)


def _setup_log(text: str) -> None:
    lines = str(text).splitlines() or [""]
    for line in lines:
        _SETUP_LINES.append(line)
        logger.info("[setup] %s", line)


def _setup_update(**changes: Any) -> None:
    with _SETUP_LOCK:
        SETUP_STATE.update(changes)


def _setup_worker(profile: str | None) -> None:
    try:
        _setup_update(running=True, error=None, profile=profile, startedAt=_now())
        result = component_manager.install(
            profile,
            progress=lambda **kw: _setup_update(**kw),
            cancel=_SETUP_CANCEL,
            log=_setup_log,
        )
        _refresh_runtime()
        _setup_update(
            running=False,
            phase="ready",
            progress=100,
            detail="组件准备完成",
            finishedAt=_now(),
            profile=result.get("profile") or profile,
        )
        logger.info("components installed: %s", result.get("profile"))
    except Exception as exc:  # noqa: BLE001
        _setup_log(f"安装失败：{exc}")
        _setup_update(
            running=False,
            phase="error",
            error=str(exc),
            detail=str(exc),
            finishedAt=_now(),
        )
        logger.exception("component install failed")


@app.get("/api/setup/status")
def setup_status() -> dict[str, Any]:
    payload = component_manager.status()
    with _SETUP_LOCK:
        payload["install"] = dict(SETUP_STATE)
    return payload


@app.post("/api/setup/start")
def setup_start(profile: str | None = Query(None)) -> dict[str, Any]:
    global _SETUP_THREAD
    if not component_manager.packaged_mode():
        raise HTTPException(400, "开发模式不需要安装组件")
    # Re-probe before each install attempt: a driver may have been installed
    # after the page was opened, and the cached probe would still say "no GPU".
    component_manager.refresh_gpu()
    available = {
        item["id"]: item for item in component_manager.available_profiles()
    }
    if profile and profile not in available:
        raise HTTPException(400, f"当前平台不支持组件方案：{profile}")
    if profile and not available[profile].get("available", True):
        reason = available[profile].get("reason") or "当前不可用"
        raise HTTPException(400, f"组件方案不可用：{reason}")
    if profile == "cuda" and not component_manager.nvidia_ready():
        raise HTTPException(400, "未检测到可用的 NVIDIA 显卡，请选择 CPU 兼容模式")
    with _SETUP_LOCK:
        if SETUP_STATE["running"]:
            return {"started": False, "running": True}
        SETUP_STATE.update(
            running=True,
            phase="check",
            progress=0,
            detail="准备安装组件",
            error=None,
            profile=profile,
            startedAt=_now(),
            finishedAt=None,
            bytes=0,
            totalBytes=0,
            speed=0,
        )
    _SETUP_CANCEL.clear()
    _SETUP_LINES.clear()
    _setup_log("=== XBass component install ===")
    gpu = component_manager.gpu_info()
    _setup_log(
        f"target: {component_manager.target_key()} · profile: {profile or 'auto'}"
    )
    _setup_log(
        "gpu: "
        + ("; ".join(gpu["names"]) if gpu["detected"] else "未检测到可用的 NVIDIA 显卡")
    )
    _SETUP_THREAD = threading.Thread(
        target=_setup_worker, args=(profile,), daemon=True, name="xbass-setup"
    )
    _SETUP_THREAD.start()
    return {"started": True, "running": True}


@app.post("/api/setup/cancel")
def setup_cancel() -> dict[str, Any]:
    _SETUP_CANCEL.set()
    _setup_log("安装已请求取消")
    return {"cancelling": True}


@app.get("/api/setup/log", response_class=PlainTextResponse)
def setup_log() -> str:
    with _SETUP_LOCK:
        lines = list(_SETUP_LINES)
    return "\n".join(lines) + ("\n" if lines else "")


def _require_components() -> None:
    if component_manager.ready():
        return
    raise HTTPException(
        409, "本地运行组件尚未准备好，请先完成首次启动安装。"
    )


def _normalize_upload_name(filename: str | None) -> str:
    name = Path(filename or "audio.wav").name
    # Re-uploading a file that an older job copied into data/input/ carries an
    # 8-hex job prefix; keep the visible title clean.
    name = re.sub(r"^[0-9a-f]{8}_", "", name) or name
    suffix = Path(name).suffix.lower()
    if suffix not in AUDIO_MEDIA_TYPES:
        raise HTTPException(400, f"unsupported audio type: {suffix}")
    return name


def _validated_key(key: str | None) -> str | None:
    requested = (key or "").strip() or None
    if requested:
        # 12 major + 12 minor ids (C, F#, Bb, Am, F#m, Bbm ...). The converter
        # also accepts long forms like "A minor" for CLI use.
        key_norm = requested.lower().replace(" ", "")
        if not re.fullmatch(r"[a-g](?:#|b)?m?(?:major|minor)?", key_norm):
            raise HTTPException(400, f"unsupported key: {requested}")
    return requested


def _validated_tuning(tuning: str | None) -> str:
    requested = (tuning or "").strip() or "4"
    if requested not in {"4", "5"}:
        raise HTTPException(400, f"unsupported tuning: {requested}")
    return requested


_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def _project_slug(name: str) -> str:
    """Folder name derived from the upload, capped so paths stay readable."""
    raw = re.split(r"[\\/]", str(name or "audio.wav"))[-1]
    # Characters that are illegal on Windows (or would break an API path) are
    # replaced instead of dropping the whole upload.
    raw = re.sub(r'[\x00-\x1f<>:"/\\|?*#%]', "_", raw).strip(" .")
    slug = (raw or "audio")[:PROJECT_SLUG_MAX].rstrip(" .") or "audio"
    if slug.split(".")[0].upper() in _WINDOWS_RESERVED_NAMES:
        slug = ("_" + slug)[:PROJECT_SLUG_MAX]
    return slug or "audio"


_RESERVED_JOB_IDS: set[str] = set()
_JOB_ID_LOCK = threading.Lock()


def _new_job_id(name: str) -> str:
    base = _project_slug(name)
    candidate = base
    index = 2
    with _JOB_ID_LOCK:
        while (
            candidate in JOBS
            or candidate in _RESERVED_JOB_IDS
            or _project_dir(candidate).exists()
        ):
            suffix = f" ({index})"
            candidate = (
                base[: max(1, PROJECT_SLUG_MAX - len(suffix))].rstrip(" .") or base[:1]
            ) + suffix
            index += 1
        _RESERVED_JOB_IDS.add(candidate)
    return candidate


def _release_job_id(job_id: str) -> None:
    with _JOB_ID_LOCK:
        _RESERVED_JOB_IDS.discard(job_id)


async def _store_upload(job_id: str, file: UploadFile, name: str) -> tuple[Path, int]:
    dest = DATA_INPUT / f"{job_id}_{name}"
    size = 0
    try:
        with dest.open("wb") as fh:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        413,
                        f"audio file too large: limit is {MAX_UPLOAD_MB} MB",
                    )
                fh.write(chunk)
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    finally:
        await file.close()
    if size == 0:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, "empty audio file")
    return dest, size


async def _queue_job(
    background_tasks: BackgroundTasks,
    file: UploadFile,
    key: str | None,
    *,
    separate: bool,
    title_override: str | None = None,
    artist: str | None = None,
    source_url: str | None = None,
    tuning: str | None = None,
) -> str:
    name = _normalize_upload_name(file.filename)
    requested_key = _validated_key(key)
    requested_tuning = _validated_tuning(tuning)
    title = (title_override or "").strip() or Path(name).stem
    artist = (artist or "").strip() or None
    source_url = (source_url or "").strip() or None
    # Name the folder from the agent-provided "Artist - Title" when available:
    # downloader filenames are often hashes or video ids.
    slug_source = f"{artist} - {title}" if artist else title
    job_id = _new_job_id(slug_source if title_override else name)
    want_separate = separate
    requested_model = SEPARATE_MODEL_DEFAULT
    try:
        dest, size = await _store_upload(job_id, file, name)
        project = _project_dir(job_id)
        project.mkdir(parents=True, exist_ok=True)
        _set(
            job_id,
            status="queued",
            stage="queued",
            stageLabel="排队中",
            progress=0,
            message="排队中",
            title=title,
            artist=artist,
            sourceUrl=source_url,
            audioName=name,
            audioBytes=size,
            requestedKey=requested_key,
            tuning=requested_tuning,
            separate=want_separate,
            separateModel=requested_model,
            createdAt=_now(),
        )
    finally:
        _release_job_id(job_id)
    _append_job_log(
        job_id,
        f"=== job {job_id} ===\n"
        f"upload: {name}\n"
        f"bytes: {size}\n"
        f"title: {title}\n"
        f"artist: {artist or '-'}\n"
        f"source: {source_url or '-'}\n"
        f"tuning: {requested_tuning}\n"
        f"separate: {want_separate} ({requested_model})\n"
        f"dest: {dest}\n",
    )
    logger.info(
        "job=%s upload name=%s bytes=%s separate=%s model=%s dest=%s",
        job_id,
        name,
        size,
        want_separate,
        requested_model,
        dest,
    )
    background_tasks.add_task(
        run_job,
        job_id,
        dest,
        title,
        requested_key,
        want_separate,
        artist,
        source_url,
        requested_tuning,
    )
    return job_id


@app.post("/api/transcribe")
async def transcribe(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    key: str | None = Form(None),
    separate: str | None = Form(None),
    title: str | None = Form(None),
    artist: str | None = Form(None),
    source_url: str | None = Form(None),
    tuning: str | None = Form(None),
) -> dict[str, str]:
    _require_components()
    want_separate = SEPARATE_DEFAULT
    if separate is not None and separate.strip():
        want_separate = separate.strip().lower() not in {"0", "false", "no", "off"}
    job_id = await _queue_job(
        background_tasks,
        file,
        key,
        separate=want_separate,
        title_override=title,
        artist=artist,
        source_url=source_url,
        tuning=tuning,
    )
    return {"jobId": job_id}


def _append_job_log(job_id: str, text: str) -> None:
    path = _project_dir(job_id) / "job.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(text if text.endswith("\n") else text + "\n")


@app.get("/api/jobs")
def list_jobs(limit: int = Query(10, ge=1, le=100)) -> dict[str, Any]:
    with LOCK:
        items = sorted(
            ((job_id, data) for job_id, data in JOBS.items() if not data.get("trashed")),
            key=lambda item: float(item[1].get("createdAt") or 0.0),
            reverse=True,
        )[:limit]
        return {"jobs": [_public_job(job_id, data) for job_id, data in items]}


@app.get("/api/trash")
def list_trash(limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    """Logically deleted jobs, newest deletion first."""
    with LOCK:
        items = sorted(
            ((job_id, data) for job_id, data in JOBS.items() if data.get("trashed")),
            key=lambda item: float(item[1].get("trashedAt") or 0.0),
            reverse=True,
        )[:limit]
        return {"jobs": [_public_job(job_id, data) for job_id, data in items]}


def _remove_project_dir(project: Path) -> None:
    """Remove a project folder; drop job.json first so it cannot resurrect."""
    if not project.is_dir():
        return
    try:
        (project / "job.json").unlink(missing_ok=True)
    except OSError:
        pass
    shutil.rmtree(project, ignore_errors=True)
    if project.exists():
        logger.warning("project directory left behind after delete: %s", project)


@app.delete("/api/trash")
def empty_trash() -> dict[str, Any]:
    """Permanently remove every logically deleted job and its project files."""
    with LOCK:
        ids = [job_id for job_id, data in JOBS.items() if data.get("trashed")]
        for job_id in ids:
            JOBS.pop(job_id, None)
    for job_id in ids:
        _remove_project_dir(PROJECTS / job_id)
        logger.info("job=%s permanently deleted", job_id)
    return {"deleted": ids, "count": len(ids)}


@app.get("/api/jobs/{job_id}")
def job(job_id: str) -> dict[str, Any]:
    if not _valid_job_id(job_id):
        raise HTTPException(404, "job not found")
    with LOCK:
        data = JOBS.get(job_id)
    if data is None:
        data = _load_job_from_disk(job_id)
    if data is None:
        raise HTTPException(404, "job not found")
    if str(data.get("status") or "") == "done":
        project = _project_dir(job_id)
        has_gp = (project / "bass.edited.gp").is_file() or (
            project / "bass.gp"
        ).is_file()
        if not project.is_dir() or not has_gp:
            with LOCK:
                JOBS.pop(job_id, None)
            logger.error(
                "job=%s marked done but project files are missing; dropping from memory",
                job_id,
            )
            raise HTTPException(404, "project files missing")
    with LOCK:
        return _public_job(job_id, data)


@app.get("/api/jobs/{job_id}/log", response_class=PlainTextResponse)
def job_log(job_id: str, tail: int = Query(200, ge=1, le=5000)) -> str:
    if not _valid_job_id(job_id):
        raise HTTPException(404, "job not found")
    path = _project_dir(job_id) / "job.log"
    if not path.is_file():
        raise HTTPException(404, "log not found")
    lines = path.read_text(encoding="utf-8").splitlines()
    return "\n".join(lines[-tail:])


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> dict[str, Any]:
    """Ask a queued/running job to stop.

    Running workers receive SIGTERM (then SIGKILL after a grace period).  A
    queued job is marked cancelled immediately and exits as soon as it would
    have acquired the worker slot, so the caller does not have to wait for the
    job ahead of it.
    """
    if not _valid_job_id(job_id):
        raise HTTPException(404, "job not found")
    with LOCK:
        data = JOBS.get(job_id)
    if data is None:
        data = _load_job_from_disk(job_id)
    if data is None:
        raise HTTPException(404, "job not found")

    status = str(data.get("status") or "")
    if status not in ("queued", "running"):
        raise HTTPException(409, f"job is not running (status={status})")

    _cancel_event(job_id).set()
    _append_job_log(job_id, "cancel requested by user")
    logger.info("job=%s cancel requested", job_id)

    if status == "queued":
        # Wake nobody: the runner is blocked on the semaphore, so surface the
        # cancellation right away instead of after the current job finishes.
        _set(
            job_id,
            status="cancelled",
            stage="cancelled",
            stageLabel="已取消",
            message="已取消",
            detail="用户取消（排队中）",
            eta=None,
            cancelRequested=True,
        )
    else:
        _set(job_id, cancelRequested=True, message="正在取消…")
        _stop_active_proc(job_id)

    return {"ok": True, "id": job_id, "status": "cancelled" if status == "queued" else "cancelling"}


# --------------------------------------------------------------------------- project files


def _proj(job_id: str) -> Path:
    if not _valid_job_id(job_id):
        raise HTTPException(404, "project not found")
    return PROJECTS / job_id


def _project_file(job_id: str, name: str) -> Path:
    p = _proj(job_id) / name
    if not p.is_file():
        raise HTTPException(404, f"{name} not found")
    return p


_EXPORT_BAD_CHARS_RE = re.compile(r'[\x00-\x1f<>:"/\\|?*#%]+')


def _clean_export_base(value: str) -> str:
    """Sanitize an export filename the same way the web client does.

    Keep in sync with ``safeExportBase`` in app/web/src/App.tsx. Unlike
    ``_project_slug`` this does not split on path separators: a song title
    such as "AC/DC" becomes "AC_DC" on both sides.
    """
    cleaned = _EXPORT_BAD_CHARS_RE.sub("_", str(value or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if cleaned.split(".")[0].upper() in _WINDOWS_RESERVED_NAMES:
        cleaned = "_" + cleaned
    return cleaned[:PROJECT_SLUG_MAX].rstrip(" .")


def _export_basename(job_id: str) -> str:
    """Use the editable song title first, then the uploaded file stem."""
    with LOCK:
        data = JOBS.get(job_id)
    if data is None:
        data = _load_job_from_disk(job_id)
    data = data or {}
    title = _clean_export_base(str(data.get("title") or ""))
    if title:
        return title
    raw_audio = str(data.get("audioName") or "")
    audio_name = re.split(r"[\\/]", raw_audio)[-1]
    stem = Path(audio_name).stem if audio_name else ""
    base = _clean_export_base(stem)
    if base:
        return base
    return _clean_export_base(job_id) or "score"


@app.get("/api/projects/{job_id}/gp")
def get_gp(job_id: str) -> FileResponse:
    project = _proj(job_id)
    edited = project / "bass.edited.gp"
    path = edited if edited.is_file() else _project_file(job_id, "bass.gp")
    return FileResponse(
        path,
        media_type="application/octet-stream",
        filename=f"{_export_basename(job_id)}-xbass.gp",
    )


@app.put("/api/projects/{job_id}/gp")
async def put_gp(
    job_id: str,
    request: Request,
    title: str | None = Query(None),
    artist: str | None = Query(None),
) -> dict[str, str]:
    project = _proj(job_id)
    body = await request.body()
    if len(body) < 100:
        raise HTTPException(400, "empty gp payload")
    if len(body) > 50 * 1024 * 1024:
        raise HTTPException(413, "gp payload too large")
    p = project / "bass.edited.gp"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(body)
    if title is not None or artist is not None:
        with LOCK:
            data = JOBS.get(job_id) or _load_job_from_disk(job_id)
            if data is not None:
                changed = False
                if title is not None:
                    clean_title = title.strip()
                    if clean_title and data.get("title") != clean_title:
                        data["title"] = clean_title
                        if isinstance(data.get("result"), dict):
                            data["result"]["title"] = clean_title
                        changed = True
                if artist is not None:
                    clean_artist = artist.strip() or None
                    if data.get("artist") != clean_artist:
                        data["artist"] = clean_artist
                        if isinstance(data.get("result"), dict):
                            data["result"]["artist"] = clean_artist
                        changed = True
                if changed:
                    _persist(job_id)
    return {"saved": str(p)}


@app.get("/api/projects/{job_id}/alphatex", response_class=PlainTextResponse)
def get_alphatex(job_id: str) -> str:
    return _project_file(job_id, "bass.alphatex").read_text(encoding="utf-8")


@app.get("/api/projects/{job_id}/midi")
def get_midi(job_id: str) -> FileResponse:
    return FileResponse(_project_file(job_id, "bass.mid"), media_type="audio/midi")


def _stems_available(data: dict[str, Any]) -> bool:
    status = data.get("status")
    # Only completed jobs expose stems; partial files from an interrupted
    # separation/transcription must never be served as finished audio.
    return not status or status == "done"


@app.get("/api/projects/{job_id}/stems")
def get_stems(job_id: str) -> dict[str, Any]:
    """Available preview tracks for a project (empty for jobs without separation)."""
    project = _proj(job_id)
    with LOCK:
        data = JOBS.get(job_id) or _load_job_from_disk(job_id) or {}
    stems_dir = project / "stems"
    return {
        "stems": (
            _stems_list(stems_dir)
            if stems_dir.is_dir() and _stems_available(data)
            else []
        ),
        "failed": data.get("separationFailed"),
        "model": data.get("separateModel"),
        "separation": data.get("separation"),
    }


@app.get("/api/projects/{job_id}/stems/{name}")
def get_stem(job_id: str, name: str) -> FileResponse:
    """Serve one stem with Range support, so the browser can seek."""
    with LOCK:
        data = JOBS.get(job_id) or _load_job_from_disk(job_id) or {}
    if not _stems_available(data):
        raise HTTPException(404, "stem not found")
    stems_dir = _proj(job_id) / "stems"
    path = _stem_path(stems_dir, name)
    if path is None:
        raise HTTPException(404, "stem not found")
    media_type = AUDIO_MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")
    return FileResponse(path, media_type=media_type)


@app.post("/api/reveal/data")
def reveal_data() -> dict[str, str]:
    """Open the local data directory in the OS file manager."""
    target = DATA_ROOT
    try:
        target.mkdir(parents=True, exist_ok=True)
        _reveal_in_file_manager(target)
    except OSError as exc:
        raise HTTPException(500, str(exc)) from exc
    return {"revealed": str(target)}


@app.post("/api/reveal/logs")
def reveal_logs() -> dict[str, str]:
    """Open the local log directory in the OS file manager."""
    target = LOGS
    try:
        target.mkdir(parents=True, exist_ok=True)
        _reveal_in_file_manager(target)
    except OSError as exc:
        raise HTTPException(500, str(exc)) from exc
    return {"revealed": str(target)}


_SYNC_TIMELINE_LOCK = threading.Lock()


def _valid_bar_start_seconds(value: Any) -> list[float] | None:
    if not isinstance(value, list) or not value:
        return None
    result: list[float] = []
    for item in value:
        if (
            isinstance(item, bool)
            or not isinstance(item, (int, float))
            or not math.isfinite(float(item))
        ):
            return None
        result.append(float(item))
    return result


def _read_bar_start_seconds(tempo_path: Path) -> list[float] | None:
    try:
        data = json.loads(tempo_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return _valid_bar_start_seconds(data.get("scoreBarStartSeconds"))


def _backfill_bar_start_seconds(project_dir: Path) -> list[float] | None:
    """Rebuild scoreBarStartSeconds for old projects from existing files."""
    tempo_path = project_dir / "tempo.json"
    midi_path = project_dir / "bass.mid"
    stats_path = project_dir / "bass.stats.json"
    if not tempo_path.is_file() or not midi_path.is_file():
        return None
    try:
        tempo = json.loads(tempo_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    job_data: dict[str, Any] = {}
    job_path = project_dir / "job.json"
    if job_path.is_file():
        try:
            job_data = json.loads(job_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            job_data = {}
    stats: dict[str, Any] = (
        job_data.get("stats") if isinstance(job_data.get("stats"), dict) else {}
    )
    if not stats and stats_path.is_file():
        # Compatibility for an old project before layout migration runs.
        try:
            stats = json.loads(stats_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            stats = {}

    cmd = [
        str(PYTHON),
        str(SCRIPTS_DIR / "midi_to_alphatex.py"),
        str(midi_path),
        "--tempo-json",
        str(tempo_path),
        "--sync-only",
        "--tuning",
        str(stats.get("tuning") or job_data.get("tuning") or "4"),
    ]
    bpm = tempo.get("bpm") or stats.get("bpm")
    if isinstance(bpm, (int, float)) and float(bpm) > 0:
        cmd += ["--bpm", f"{float(bpm):.4f}"]
    max_fret = stats.get("maxFret")
    if isinstance(max_fret, int) and max_fret > 0:
        cmd += ["--max-fret", str(max_fret)]
    key_arg: str | None = None
    if isinstance(stats.get("keyToken"), str) and stats["keyToken"]:
        key_arg = stats["keyToken"]
    elif isinstance(stats.get("key"), str) and stats["key"]:
        minor = stats.get("keyMode") == "minor"
        key_arg = f"{stats['key']}m" if minor else stats["key"]
    if key_arg:
        cmd += ["--key", key_arg]
    bass_audio = project_dir / "stems" / "bass.wav"
    if bass_audio.is_file():
        cmd += ["--audio", str(bass_audio)]
    try:
        proc = subprocess.run(
            cmd,
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=180,
            **_no_window(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning(
            "score timeline backfill failed for %s: %s", project_dir.name, exc
        )
        return None
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-400:]
        logger.warning(
            "score timeline backfill failed for %s (exit %s): %s",
            project_dir.name,
            proc.returncode,
            detail,
        )
        return None
    return _read_bar_start_seconds(tempo_path)


def _project_bar_start_seconds(project_dir: Path) -> list[float] | None:
    tempo_path = project_dir / "tempo.json"
    if not tempo_path.is_file():
        return None
    existing = _read_bar_start_seconds(tempo_path)
    if existing is not None:
        return existing
    with _SYNC_TIMELINE_LOCK:
        existing = _read_bar_start_seconds(tempo_path)
        if existing is not None:
            return existing
        return _backfill_bar_start_seconds(project_dir)


@app.get("/api/projects/{job_id}/sync")
def project_sync(job_id: str) -> dict[str, Any]:
    """Return each rendered master bar's real start time in the stem audio."""
    project_dir = _proj(job_id)
    if not project_dir.is_dir():
        raise HTTPException(404, "project not found")
    return {"barStartSeconds": _project_bar_start_seconds(project_dir)}


_CHORDS_LOCK = threading.Lock()


def _project_chords(project_dir: Path) -> dict[str, Any]:
    """Return cached per-bar chord recognition, computing it on first request."""
    chords_path = project_dir / "chords.json"
    with _CHORDS_LOCK:
        if chords_path.is_file():
            try:
                cached = json.loads(chords_path.read_text(encoding="utf-8"))
                if isinstance(cached, dict) and isinstance(cached.get("bars"), list):
                    return cached
            except (OSError, ValueError):
                pass
        # Old projects may not have scoreBarStartSeconds yet; the sync
        # timeline backfill writes it into tempo.json, which the chord
        # recognizer needs for bar alignment.
        _project_bar_start_seconds(project_dir)
        script = SCRIPTS_DIR / "recognize_chords.py"
        if not script.is_file():
            raise HTTPException(500, "chord recognition script missing")
        try:
            proc = subprocess.run(
                [str(PYTHON), str(script), str(project_dir)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=int(os.environ.get("XBASS_CHORDS_TIMEOUT", "240")),
                **_no_window(),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.warning("chord recognition failed for %s: %s", project_dir.name, exc)
            raise HTTPException(500, f"chord recognition failed: {exc}") from exc
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            msg = detail[-1] if detail else f"exit {proc.returncode}"
            logger.warning("chord recognition failed for %s: %s", project_dir.name, msg)
            raise HTTPException(500, f"chord recognition failed: {msg}")
        try:
            data = json.loads(chords_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("chord result unreadable for %s: %s", project_dir.name, exc)
            raise HTTPException(500, "chord result unreadable") from exc
        if not isinstance(data, dict) or not isinstance(data.get("bars"), list):
            raise HTTPException(500, "chord result malformed")
        return data


@app.get("/api/projects/{job_id}/chords")
def project_chords(job_id: str) -> dict[str, Any]:
    """Per-bar recognized chords (cached in the project's chords.json)."""
    project_dir = _proj(job_id)
    if not project_dir.is_dir():
        raise HTTPException(404, "project not found")
    return _project_chords(project_dir)


@app.post("/api/projects/{job_id}/reveal")
def reveal_project(job_id: str) -> dict[str, str]:
    """Open the project's stem folder in the OS file manager."""
    project_dir = _proj(job_id)
    if not project_dir.is_dir():
        raise HTTPException(404, "project not found")
    target = project_dir / "stems"
    if not target.is_dir():
        target = project_dir
    try:
        _reveal_in_file_manager(target)
    except OSError as exc:
        raise HTTPException(500, str(exc)) from exc
    return {"revealed": str(target)}


@app.get("/api/projects/{job_id}")
def project(job_id: str) -> dict[str, Any]:
    d = _proj(job_id)
    if not d.is_dir():
        raise HTTPException(404, "project not found")
    return {
        "id": job_id,
        "files": sorted(p.name for p in d.iterdir()),
    }


@app.post("/api/projects/{job_id}/trash")
def trash_project(job_id: str) -> dict[str, Any]:
    """Logical delete: hide the job from task lists, keep its files on disk."""
    d = _proj(job_id)
    with LOCK:
        data = JOBS.get(job_id)
        if data is None:
            data = _load_job_from_disk(job_id)
    if data is None and not d.is_dir():
        raise HTTPException(404, "project not found")
    if data is not None and data.get("status") in ("queued", "running"):
        raise HTTPException(409, "任务进行中，不能删除")
    with LOCK:
        data = JOBS.setdefault(job_id, {"id": job_id})
        data["trashed"] = True
        data["trashedAt"] = _now()
        _persist(job_id)
        view = _public_job(job_id, data)
    logger.info("job=%s moved to trash", job_id)
    return view


@app.post("/api/projects/{job_id}/restore")
def restore_project(job_id: str) -> dict[str, Any]:
    """Undo a logical delete: show the job in task lists again."""
    _proj(job_id)
    with LOCK:
        data = JOBS.get(job_id)
        if data is None:
            data = _load_job_from_disk(job_id)
    if data is None:
        raise HTTPException(404, "project not found")
    with LOCK:
        data = JOBS.setdefault(job_id, {"id": job_id})
        data.pop("trashed", None)
        data.pop("trashedAt", None)
        _persist(job_id)
        view = _public_job(job_id, data)
    logger.info("job=%s restored from trash", job_id)
    return view


@app.delete("/api/projects/{job_id}")
def delete_project(job_id: str) -> dict[str, str]:
    d = _proj(job_id)
    with LOCK:
        data = JOBS.get(job_id)
    if data is not None and data.get("status") in ("queued", "running"):
        raise HTTPException(409, "任务进行中，不能删除")
    if not d.is_dir() and data is None:
        raise HTTPException(404, "project not found")

    with LOCK:
        JOBS.pop(job_id, None)
    _remove_project_dir(d)
    logger.info("job=%s deleted", job_id)
    return {"deleted": job_id}


# --------------------------------------------------------------------------- web app

# Serve the built frontend from the same origin as the API. Development still
# uses Vite on :5173 with its /api proxy; this mount only exists once
# app/web/dist has been built (the desktop launcher relies on it).
class _SPAStaticFiles(StaticFiles):
    @staticmethod
    def _cache_headers(response, *, html: bool, path: str):
        if html:
            # index.html names hashed chunks. If the browser reuses an old
            # copy after an upgrade it asks for chunks that no longer exist,
            # which breaks dynamic imports such as the PDF exporter.
            response.headers["Cache-Control"] = "no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        elif path.startswith("assets/"):
            response.headers.setdefault(
                "Cache-Control", "public, max-age=31536000, immutable"
            )
        return response

    async def get_response(self, path: str, scope: dict[str, Any]):
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404:
                raise
        else:
            is_html = path == "" or path.endswith(".html") or not Path(path).suffix
            return self._cache_headers(response, html=is_html, path=path)
        if path == "api" or path.startswith("api/"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        # Unknown asset files should stay 404; only extensionless client-side
        # paths fall back to index.html.
        if Path(path).suffix:
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        try:
            response = await super().get_response("index.html", scope)
        except StarletteHTTPException:
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        return self._cache_headers(response, html=True, path="index.html")


if (WEB_DIST / "index.html").is_file():
    app.mount("/", _SPAStaticFiles(directory=str(WEB_DIST), html=True), name="web")