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

import json
import importlib.util
import logging
import logging.handlers
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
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
DRUM_WORKER = ROOT / "scripts" / "drum_worker.py"
DRUM_CONVERTER = ROOT / "scripts" / "drum_midi_to_alphatex.py"
SEPARATOR = ROOT / "scripts" / "separate_worker.py"


def _node_path() -> str:
    override = (os.environ.get("XBASS_NODE") or "").strip()
    if override:
        return override
    return component_manager.tool_path("node") or "node"


def _ffmpeg_path() -> str | None:
    override = (os.environ.get("XBASS_FFMPEG") or "").strip()
    if override:
        return override
    return component_manager.tool_path("ffmpeg")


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


LOG_FORMAT = logging.Formatter(
    "%(asctime)s.%(msecs)03d %(levelname)-5s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

logger = logging.getLogger("xbass")
logger.setLevel(logging.INFO)
logger.propagate = False
if not logger.handlers:
    _file_handler = logging.handlers.RotatingFileHandler(
        LOGS / "xbass-api.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8"
    )
    _file_handler.setFormatter(LOG_FORMAT)
    _console_handler = logging.StreamHandler()
    _console_handler.setFormatter(LOG_FORMAT)
    logger.addHandler(_file_handler)
    logger.addHandler(_console_handler)

logging.getLogger("uvicorn.access").addFilter(_DropPollingAccessLog())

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
    "beat": "检测 BPM",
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
    ("beat", "检测 BPM"),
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


def _drum_key(job_id: str) -> str:
    """Separate cancellation/process slot for a project's drum sub-task."""
    return f"{job_id}::drums"


def _drum_task_active(data: dict[str, Any] | None) -> bool:
    drum = (data or {}).get("drum")
    return bool(isinstance(drum, dict) and drum.get("status") in ("queued", "running"))


def _drum_run_matches(job_id: str, run_id: str) -> bool:
    with LOCK:
        drum = (JOBS.get(job_id) or {}).get("drum")
        return isinstance(drum, dict) and drum.get("runId") == run_id


def _set_drum(
    job_id: str,
    *,
    expect_run: str | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Update the optional drum-score task without touching the main job status."""
    with LOCK:
        job = JOBS.get(job_id)
        if not job:
            return {}
        drum = job.setdefault("drum", {})
        if not isinstance(drum, dict):
            drum = {}
            job["drum"] = drum
        if expect_run is not None and drum.get("runId") != expect_run:
            return dict(drum)
        drum.update(kwargs)
        now = _now()
        drum["updatedAt"] = now
        job["updatedAt"] = now
        _persist(job_id)
        return dict(drum)


def _drum_raise_if_cancelled(job_id: str, run_id: str | None = None) -> None:
    key = _drum_key(job_id)
    if run_id is not None and not _drum_run_matches(job_id, run_id):
        raise JobCancelled(key)
    with ACTIVE_LOCK:
        event = CANCEL_EVENTS.get(key)
    if event is not None and event.is_set():
        raise JobCancelled(key)


def _remove_drum_outputs(project: Path) -> None:
    for name in (
        "drums.mid",
        "drums.alphatex",
        "drums.gp",
        "drums.edited.gp",
        "drums.stats.json",
    ):
        (project / name).unlink(missing_ok=True)


def _read_json_file(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _drum_view(job_id: str, data: dict[str, Any]) -> dict[str, Any]:
    """Public view of the drum sub-task, including files from older projects."""
    project = PROJECTS / job_id
    stored = data.get("drum")
    drum = dict(stored) if isinstance(stored, dict) else {}
    status = str(drum.get("status") or "")
    gp_file = project / "drums.gp"
    if status == "done" and not gp_file.is_file():
        drum = {}
        status = ""
    if status not in ("queued", "running", "done", "error", "cancelled"):
        if gp_file.is_file():
            stats = _read_json_file(project / "drums.stats.json")
            drum = {
                "status": "done",
                "progress": 100.0,
                "detail": (
                    f"鼓谱完成 · {stats.get('notes', 0)} 个鼓点 · "
                    f"{stats.get('bars', 1)} 小节"
                ),
                "stats": stats,
                "elapsed": stats.get("elapsed"),
            }
            status = "done"
        else:
            drum = {"status": "idle", "progress": 0.0, "detail": ""}
            status = "idle"
    drum["status"] = status
    drum.pop("pid", None)
    drum.pop("runId", None)
    drum["available"] = bool(
        (project / "stems").is_dir() and _stem_path(project / "stems", "drums")
    )
    if status == "done":
        drum["gpUrl"] = f"/api/projects/{job_id}/scores/drums/gp"
        drum["alphatexUrl"] = f"/api/projects/{job_id}/scores/drums/alphatex"
        drum["midiUrl"] = f"/api/projects/{job_id}/scores/drums/midi"
    return drum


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
    view["drum"] = _drum_view(job_id, data)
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
        return any(
            "dettato_worker.py" in part or "drum_worker.py" in part
            for part in cmdline
        )
    except Exception:  # noqa: BLE001
        pass
    try:
        out = subprocess.run(
            ["ps", "-o", "command=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=2,
        ).stdout
        return "dettato_worker.py" in out or "drum_worker.py" in out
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
        changed = False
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
            changed = True
        drum = data.get("drum")
        if isinstance(drum, dict) and drum.get("status") in ("queued", "running"):
            pid = drum.get("pid")
            if isinstance(pid, int) and _pid_alive(pid) and _is_worker_pid(pid):
                try:
                    os.kill(pid, signal.SIGTERM)
                    logger.info("job=%s stopped orphan drum worker pid=%s", job_id, pid)
                except Exception:  # noqa: BLE001
                    pass
            drum.update(
                status="error",
                detail="服务重启，鼓谱生成已中断",
                error="上次鼓谱生成没有正常结束，可以重试。",
                updatedAt=_now(),
            )
            drum.pop("pid", None)
            changed = True
        with LOCK:
            JOBS[job_id] = data
            if changed:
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
    dettato_cached = all((hub / f"models--kobimusic--{name}").is_dir() for name in names)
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


# --------------------------------------------------------------------------- drum sub-task


def _run_drum_stream(
    job_id: str,
    run_id: str,
    cmd: list[str],
    cwd: Path,
    jlog: JobLog,
    *,
    on_event: Any = None,
    timeout: int = 3600,
) -> None:
    """Run one command for the optional drum task with separate progress/cancel."""
    key = _drum_key(job_id)
    _drum_raise_if_cancelled(job_id, run_id)
    env = _worker_env()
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
        ACTIVE_PROCS[key] = proc
    with LOCK:
        job = JOBS.get(job_id)
        if job and isinstance(job.get("drum"), dict):
            if job["drum"].get("runId") == run_id:
                job["drum"]["pid"] = proc.pid
            else:
                try:
                    proc.terminate()
                except Exception:  # noqa: BLE001
                    pass

    timed_out = threading.Event()
    stop_watch = threading.Event()
    state_error: dict[str, str | None] = {"msg": None}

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
                if (
                    job
                    and isinstance(job.get("drum"), dict)
                    and job["drum"].get("runId") == run_id
                ):
                    peak = max(float(job["drum"].get("peakMemoryMB") or 0.0), rss)
                    job["drum"]["peakMemoryMB"] = round(peak, 1)
            if rss > MAX_WORKER_MB:
                msg = f"内存占用过高（{rss:.0f} MB，上限 {MAX_WORKER_MB} MB），鼓谱生成已中止。"
                jlog.write(msg, "ERROR")
                state_error["msg"] = msg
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
                if event.get("event") == "error":
                    state_error["msg"] = str(event.get("message") or "鼓点识别失败")
                    jlog.write(f"worker error: {state_error['msg']}", "ERROR")
                    continue
                if on_event is not None:
                    on_event(event)
            else:
                jlog.write(line)
        returncode = proc.wait()
    finally:
        timer.cancel()
        stop_watch.set()
        watcher.join(timeout=2)
        with ACTIVE_LOCK:
            ACTIVE_PROCS.pop(key, None)
        with LOCK:
            job = JOBS.get(job_id)
            if (
                job
                and isinstance(job.get("drum"), dict)
                and job["drum"].get("runId") == run_id
            ):
                job["drum"].pop("pid", None)
                _persist(job_id)

    if timed_out.is_set():
        raise RuntimeError(f"鼓谱生成超时（{timeout}s）")
    _drum_raise_if_cancelled(job_id, run_id)
    if returncode != 0:
        raise RuntimeError(state_error["msg"] or f"命令失败（exit {returncode}）")


def run_drum_job(job_id: str, run_id: str) -> None:
    """Generate an optional read-only drum score after the bass job is done."""
    if not _drum_run_matches(job_id, run_id):
        return
    project = _project_dir(job_id)
    jlog = JobLog(job_id)
    started = _now()
    work = project / "drums_work"
    key = _drum_key(job_id)
    try:
        _drum_raise_if_cancelled(job_id, run_id)
        jlog.write("=== drum score ===")
        _set_drum(
            job_id,
            expect_run=run_id,
            status="queued",
            stage="queued",
            progress=0.0,
            detail="排队中（同一时间只处理一个任务）",
            error=None,
            cancelRequested=False,
        )
        with JOB_SEMAPHORE:
            _drum_raise_if_cancelled(job_id, run_id)
            if SHUTTING_DOWN.is_set():
                raise RuntimeError("服务已停止，鼓谱生成已中断")
            _set_drum(
                job_id,
                expect_run=run_id,
                status="running",
                stage="drums",
                progress=2.0,
                detail="准备鼓谱转写",
                startedAt=_now(),
            )
            jlog.write("drum worker slot acquired")
            shutil.rmtree(work, ignore_errors=True)
            work.mkdir(parents=True, exist_ok=True)
            drum_audio = _stem_path(project / "stems", "drums")
            if drum_audio is None:
                raise RuntimeError("项目里没有分轨鼓轨，无法生成鼓谱")

            def on_worker_event(event: dict[str, Any]) -> None:
                if event.get("event") != "stage":
                    return
                stage = str(event.get("stage") or "transcribe")
                fraction = max(0.0, min(1.0, float(event.get("fraction") or 0.0)))
                ranges = {
                    "load": (3.0, 10.0),
                    "audio": (10.0, 13.0),
                    "transcribe": (13.0, 75.0),
                    "save": (75.0, 80.0),
                }
                lo, hi = ranges.get(stage, (13.0, 75.0))
                _set_drum(
                    job_id,
                    expect_run=run_id,
                    status="running",
                    progress=round(lo + (hi - lo) * fraction, 1),
                    detail=str(event.get("detail") or "识别鼓点中")[:400],
                    peakMemoryMB=event.get("mem_mb"),
                )

            jlog.write(f"drum input: {drum_audio.name}")
            _run_drum_stream(
                job_id,
                run_id,
                [
                    str(PYTHON),
                    str(DRUM_WORKER),
                    str(drum_audio),
                    "--out",
                    str(work),
                    "--device",
                    DEVICE,
                    "--max-rss-mb",
                    str(MAX_WORKER_MB),
                ],
                ROOT,
                jlog,
                on_event=on_worker_event,
                timeout=int(os.environ.get("XBASS_DRUM_TIMEOUT", "3600")),
            )
            _drum_raise_if_cancelled(job_id, run_id)
            midi = work / "drums.mid"
            if not midi.is_file():
                raise RuntimeError("鼓点模型没有生成 drums.mid")
            shutil.copyfile(midi, project / "drums.mid")
            drum_summary = _read_json_file(work / "drums.json")
            jlog.write(
                f"drums: {drum_summary.get('hitCount', 0)} hits, "
                f"model={drum_summary.get('model')}"
            )

            # Old projects may predate tempo.json. Beat This! is best-effort:
            # without it the converter falls back to a steady 120 BPM grid.
            tempo_file = project / "tempo.json"
            if not tempo_file.is_file():
                _set_drum(
                    job_id,
                    expect_run=run_id,
                    status="running",
                    progress=81.0,
                    detail="补充检测节拍（Beat This!）",
                )
                bpm_audio = (
                    _stem_path(project / "stems", "original")
                    or _stem_path(project / "stems", "bass")
                    or drum_audio
                )
                if bpm_audio is not None:
                    try:
                        _run_drum_stream(
                            job_id,
                            run_id,
                            [
                                str(PYTHON),
                                str(ROOT / "scripts" / "detect_tempo.py"),
                                str(bpm_audio),
                                "-o",
                                str(tempo_file),
                                "--device",
                                DEVICE,
                            ],
                            ROOT,
                            jlog,
                            timeout=int(os.environ.get("XBASS_BEAT_TIMEOUT", "900")),
                        )
                    except JobCancelled:
                        raise
                    except Exception as exc:  # noqa: BLE001 - tempo is best-effort
                        jlog.write(f"drum tempo detection failed: {exc!r}", "WARNING")

            _drum_raise_if_cancelled(job_id, run_id)
            with LOCK:
                project_data = dict(JOBS.get(job_id) or {})
            title = str(project_data.get("title") or job_id)
            artist = str(project_data.get("artist") or "Unknown")
            _set_drum(
                job_id,
                expect_run=run_id,
                status="running",
                progress=85.0,
                detail="生成鼓谱 alphaTex",
            )
            tex = project / "drums.alphatex"
            stats_file = project / "drums.stats.json"
            stats_file.unlink(missing_ok=True)
            convert_cmd = [
                str(PYTHON),
                str(DRUM_CONVERTER),
                str(project / "drums.mid"),
                "-o",
                str(tex),
                "--title",
                title,
                "--artist",
                artist,
                "--stats-json",
                str(stats_file),
            ]
            if tempo_file.is_file():
                convert_cmd += ["--tempo-json", str(tempo_file)]
            _run_drum_stream(job_id, run_id, convert_cmd, ROOT, jlog, timeout=600)
            stats = _read_json_file(stats_file)
            if drum_summary.get("model"):
                stats["model"] = drum_summary.get("model")
            stats["elapsed"] = round(_now() - started, 1)
            stats_file.write_text(
                json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8"
            )
            jlog.write(
                "drum stats: "
                + json.dumps(
                    {
                        k: stats.get(k)
                        for k in ("notes", "bars", "bpm", "droppedUnsupported", "empty")
                    },
                    ensure_ascii=False,
                )
            )

            _drum_raise_if_cancelled(job_id, run_id)
            _set_drum(
                job_id,
                expect_run=run_id,
                status="running",
                progress=94.0,
                detail="生成 Guitar Pro 7 文件",
            )
            gp = project / "drums.gp"
            _run_drum_stream(
                job_id,
                run_id,
                [
                    NODE,
                    str(ROOT / "app" / "web" / "scripts" / "alphatex-to-gp7.mjs"),
                    str(tex),
                    str(gp),
                ],
                ROOT / "app" / "web",
                jlog,
                timeout=600,
            )
            _drum_raise_if_cancelled(job_id, run_id)
            elapsed = round(_now() - started, 1)
            _set_drum(
                job_id,
                expect_run=run_id,
                status="done",
                stage="done",
                progress=100.0,
                detail=(
                    f"鼓谱完成 · {stats.get('notes', 0)} 个鼓点 · "
                    f"{stats.get('bars', 1)} 小节"
                ),
                error=None,
                elapsed=elapsed,
                stats=stats,
                cancelRequested=False,
            )
            jlog.write(f"drum score done in {elapsed}s")
    except JobCancelled:
        elapsed = round(_now() - started, 1)
        jlog.write("drum score cancelled by user", "WARNING")
        if _drum_run_matches(job_id, run_id):
            _remove_drum_outputs(project)
        _set_drum(
            job_id,
            expect_run=run_id,
            status="cancelled",
            stage="cancelled",
            progress=0.0,
            detail="已取消",
            error=None,
            elapsed=elapsed,
            cancelRequested=True,
        )
    except Exception as exc:  # noqa: BLE001 - drum failure never changes the bass job
        elapsed = round(_now() - started, 1)
        if SHUTTING_DOWN.is_set():
            message = "服务已停止，鼓谱生成已中断，可以重试。"
            detail = "服务已停止，鼓谱生成已中断"
            logger.info("job=%s drum task interrupted by shutdown", job_id)
        else:
            message = str(exc)[-4000:] or type(exc).__name__
            detail = "鼓谱生成失败"
            logger.exception("job=%s drum task failed", job_id)
            jlog.write(f"DRUM ERROR {exc!r}", "ERROR")
        if _drum_run_matches(job_id, run_id):
            _remove_drum_outputs(project)
        _set_drum(
            job_id,
            expect_run=run_id,
            status="error",
            stage="error",
            progress=0.0,
            detail=detail,
            error=message,
            elapsed=elapsed,
            cancelRequested=False,
        )
    finally:
        jlog.close()
        with LOCK:
            job = JOBS.get(job_id)
            drum = job.get("drum") if job else None
            current_run = drum.get("runId") if isinstance(drum, dict) else None
        if current_run == run_id:
            # A newer run (started right after a cancel) owns drums_work and the
            # cancel slot now; do not let the old background task disturb it.
            shutil.rmtree(work, ignore_errors=True)
            with ACTIVE_LOCK:
                CANCEL_EVENTS.pop(key, None)
            with LOCK:
                job = JOBS.get(job_id)
                if (
                    job
                    and isinstance(job.get("drum"), dict)
                    and job["drum"].get("runId") == run_id
                ):
                    job["drum"].pop("pid", None)
                    _persist(job_id)


# --------------------------------------------------------------------------- stems


STEM_LABELS: dict[str, str] = {
    "original": "原曲",
    "bass": "贝斯",
    "drums": "鼓",
    "vocals": "人声",
    "other": "其他",
}
STEM_ORDER = ("original", "bass", "drums", "vocals", "other")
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


def _link_named_audio(audio: Path, dest: Path) -> Path:
    """Hard-link (or copy) an upload to a fixed stem name such as bass.wav."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    try:
        os.link(audio, dest)
    except OSError:
        shutil.copyfile(audio, dest)
    return dest


def _link_source_audio(audio: Path, stems_dir: Path) -> None:
    """Expose the uploaded mix next to its stems for A/B listening.

    A hard link costs no extra disk space (uploads live under data/input, same
    volume) and keeps working if the input file is ever cleaned up.
    """
    dest = stems_dir / f"original{audio.suffix.lower()}"
    if dest.exists():
        return
    try:
        os.link(audio, dest)
    except OSError:
        shutil.copyfile(audio, dest)


# libsndfile (used by Demucs and Beat This!) cannot decode these containers.
# Phone recordings are usually m4a/aac, so transcode them once up front and use
# the WAV for analysis while the original stays available for stem preview.
_TRANSCODE_SUFFIXES = {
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


def _prepare_analysis_audio(audio: Path, project: Path, jlog) -> Path:
    """Return a libsndfile-readable file for separation and tempo detection."""
    if audio.suffix.lower() not in _TRANSCODE_SUFFIXES:
        return audio
    # FFMPEG already covers XBASS_FFMPEG and the component-managed binary in
    # XBASS_HOME/bin, which is where packaged builds put it.  shutil.which()
    # alone only sees the system PATH, so webm/opus uploads failed with
    # "format not recognised" on machines without a global ffmpeg.
    ffmpeg = FFMPEG or shutil.which("ffmpeg")
    if not ffmpeg:
        jlog.write(
            f"audio: {audio.name} needs ffmpeg to decode; install it or set XBASS_FFMPEG",
            "WARNING",
        )
        return audio
    out = project / "analysis.wav"
    try:
        jlog.write(f"audio: decoding {audio.name} -> {out.name} (ffmpeg)")
        subprocess.run(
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
            check=True,
            capture_output=True,
            timeout=1800,
            **_no_window(),
        )
    except Exception as exc:  # noqa: BLE001 - keep the original on failure
        jlog.write(f"audio: ffmpeg decode failed ({exc}); using original", "WARNING")
        return audio
    if not out.is_file() or out.stat().st_size == 0:
        jlog.write("audio: ffmpeg produced no output; using original", "WARNING")
        return audio
    return out


def _reveal_in_file_manager(path: Path) -> None:
    """Open the local file manager at path, selecting files where supported."""
    system = platform.system()
    if system == "Darwin":
        args = ["open", str(path)]
        if path.is_file():
            args = ["open", "-R", str(path)]
    elif system == "Windows":
        args = ["explorer", str(path)]
        if path.is_file():
            args = ["explorer", f"/select,{path}"]
    else:
        target = path if path.is_dir() else path.parent
        args = ["xdg-open", str(target)]
    subprocess.Popen(
        args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=os.name != "nt",
        **_no_window(),
    )


# --------------------------------------------------------------------------- job runner


def run_job(
    job_id: str,
    audio: Path,
    title: str,
    key: str | None = None,
    separate: bool | None = None,
    input_mode: str = "auto",
    artist: str | None = None,
    source_url: str | None = None,
) -> None:
    project = _project_dir(job_id)
    project.mkdir(parents=True, exist_ok=True)
    jlog = JobLog(job_id)
    started = _now()
    uploaded_bass = input_mode == "bass"
    separate = False if uploaded_bass else (
        SEPARATE_DEFAULT if separate is None else bool(separate)
    )
    model = "uploaded" if uploaded_bass else SEPARATE_MODEL_DEFAULT
    artist = (artist or "").strip() or None
    source_url = (source_url or "").strip() or None
    try:
        # A cancel can land between the upload response and this background
        # task starting; do not clear the flag or that request would be lost.
        _raise_if_cancelled(job_id)
        jlog.write(f"queued: {audio.name} ({audio.stat().st_size} bytes)")
        if uploaded_bass:
            jlog.write("input: uploaded bass stem; Demucs will be skipped")
        _set(
            job_id,
            status="queued",
            stage="queued",
            stageLabel="排队中",
            progress=0,
            message="排队中（同一时间只处理一个任务）",
            startedAt=started,
            inputMode="stems" if uploaded_bass else "auto",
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
                stage="transcribe" if uploaded_bass else "separate",
                stageLabel=(
                    STAGE_LABELS["transcribe"] if uploaded_bass else STAGE_LABELS["separate"]
                ),
                progress=40 if uploaded_bass else 4,
                message="开始处理",
                startedAt=_now(),
            )
            jlog.write("worker slot acquired")
            _set(
                job_id,
                separate=separate,
                separateModel=model,
                inputMode="stems" if uploaded_bass else "auto",
            )

            # m4a/aac uploads cannot be decoded by libsndfile, which Demucs and
            # Beat This! use. Transcode once for analysis; keep the original
            # upload for the "original" preview in the browser.
            source_audio = audio
            analysis_audio = _prepare_analysis_audio(source_audio, project, jlog)

            # Separation runs before transcription: Dettato only hears the bass
            # stem, which removes drums/guitar bleed from the note decisions.
            # BPM detection normally uses the original mix; with an uploaded
            # bass stem that file is the only thing we have, so use it and
            # warn in the UI that the BPM may be less reliable.
            bass_audio = analysis_audio
            bpm_audio = analysis_audio
            bpm_input = "bass" if uploaded_bass else "original"
            bass_only = uploaded_bass
            if uploaded_bass:
                stems_dir = project / "stems"
                bass_stem = _link_named_audio(
                    source_audio, stems_dir / f"bass{source_audio.suffix.lower()}"
                )
                _mark_stage(job_id, "separate", "skipped", detail="使用上传贝斯轨")
                _set(
                    job_id,
                    separate=False,
                    inputMode="stems",
                    bpmInput="bass",
                    separation={
                        "source": "uploaded",
                        "model": "uploaded",
                        "files": {
                            "bass": {
                                "name": "bass",
                                "file": bass_stem.name,
                                "bytes": bass_stem.stat().st_size,
                            }
                        },
                        "stems": ["bass"],
                    },
                    stems=_stems_list(stems_dir),
                    separationFailed=None,
                    detail="使用上传贝斯轨",
                )
                jlog.write("stage: 跳过分轨（使用上传贝斯轨）")
            elif separate:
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
                    summary = json.loads(
                        (stems_dir / "separation.json").read_text(encoding="utf-8")
                    )
                    stem_bass = stems_dir / "bass.wav"
                    if not stem_bass.is_file():
                        raise RuntimeError("分轨没有产出 bass.wav")
                    _link_source_audio(source_audio, stems_dir)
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
            midi = mids[0]
            shutil.copyfile(midi, project / "bass.mid")
            jlog.write(f"MIDI: {midi} -> {project / 'bass.mid'}")

            # Detect the real tempo from the original recording. This is local
            # (Beat This!) and must not fail the whole transcription: a failed
            # detection falls back to the tempo stored in the MIDI file.
            bpm_source_label = "贝斯轨" if bpm_input == "bass" else "原曲"
            _set(
                job_id,
                stage="beat",
                stageLabel=STAGE_LABELS["beat"],
                progress=90,
                detail=f"分析{bpm_source_label}节拍（Beat This!）",
                bpmInput=bpm_input,
            )
            jlog.write(f"stage: 检测 BPM（Beat This!，{bpm_source_label}）")
            tempo_file = project / "tempo.json"
            bpm: float | None = None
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
                _set(
                    job_id,
                    bpm=round(bpm, 2),
                    bpmSource="beat_this",
                    detail=f"检测到 {bpm:.2f} BPM",
                )
                jlog.write(f"tempo: {bpm:.2f} BPM ({tempo.get('beatCount')} beats)")
            except JobCancelled:
                raise
            except Exception as exc:  # noqa: BLE001 - tempo is best-effort
                jlog.write(f"tempo detection failed: {exc!r}; using MIDI tempo", "WARNING")
                _set(
                    job_id,
                    bpmSource="midi",
                    detail="测速失败，回退到 MIDI 中的 120 BPM",
                )
                _mark_stage(
                    job_id,
                    "beat",
                    "skipped",
                    detail="测速失败，回退 120 BPM",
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
                artist or "Unknown",
                "--stats-json",
                str(stats_file),
            ]
            if bpm:
                tex_cmd += ["--bpm", f"{bpm:.4f}"]
            if tempo_file.is_file():
                # Beat/downbeat timestamps let the converter put bar lines on
                # the recording's downbeats instead of an arbitrary t=0 grid.
                tex_cmd += ["--tempo-json", str(tempo_file)]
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
            if stats:
                jlog.write(
                    "stats: "
                    + json.dumps(
                        {
                            k: stats.get(k)
                            for k in ("notes", "bars", "droppedNotes", "key", "bpm")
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
                    + (f" · {bpm:.1f} BPM" if bpm else "")
                    + (f" · {_key_label(score_key)}" if score_key else "")
                ),
                elapsed=elapsed,
                eta=0,
                result={
                    "title": title,
                    "artist": artist,
                    "gp": f"/api/projects/{job_id}/gp",
                    "alphatex": f"/api/projects/{job_id}/alphatex",
                    "midi": f"/api/projects/{job_id}/midi",
                    "bpm": round(bpm, 2) if bpm else stats.get("bpm"),
                    "key": score_key or stats.get("key"),
                    "notes": stats.get("notes"),
                    "bars": stats.get("bars"),
                    "droppedNotes": stats.get("droppedNotes"),
                    "pitchLow": stats.get("pitchLow"),
                    "pitchHigh": stats.get("pitchHigh"),
                    "pitchLowName": stats.get("pitchLowName"),
                    "pitchHighName": stats.get("pitchHighName"),
                    "tuning": stats.get("tuning"),
                    "transposeSemitones": stats.get("transposeSemitones"),
                    "sourceKey": stats.get("sourceKey"),
                    "sourceKeyMode": stats.get("sourceKeyMode"),
                    "keyMode": stats.get("keyMode"),
                },
            )
            jlog.write(f"done in {elapsed}s")
    except JobCancelled:
        elapsed = round(_now() - started, 1)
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
        # Decoded copies are only needed while the job runs; the original
        # upload stays in stems/original.* for preview.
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
        "XBass API ready: device=%s max_worker_mb=%s home=%s",
        DEVICE,
        MAX_WORKER_MB,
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
            drum = job.get("drum")
            if isinstance(drum, dict) and drum.get("status") in ("queued", "running"):
                drum.update(
                    status="error",
                    detail="服务已停止，鼓谱生成已中断",
                    error="服务停止/重启导致鼓谱生成中断，可以重试。",
                    updatedAt=_now(),
                )
                drum.pop("pid", None)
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
        "pid": os.getpid(),
        "packaged": component_manager.packaged_mode(),
        "device": DEVICE,
        "dettato": DETTATO.exists() or _module_exists("dettato"),
        "node": NODE,
        "web": (WEB_DIST / "index.html").is_file(),
        "maxWorkerMB": MAX_WORKER_MB,
        "maxUploadMB": MAX_UPLOAD_MB,
        "setup": SETUP_STATE["phase"],
        "setupReady": component_manager.ready(),
    }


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
_SETUP_LOG = (HOME_DIR / "logs" / "setup.log") if HOME_DIR else (LOGS / "setup.log")


def _setup_log(text: str) -> None:
    try:
        _SETUP_LOG.parent.mkdir(parents=True, exist_ok=True)
        with _SETUP_LOG.open("a", encoding="utf-8") as fh:
            fh.write(text if text.endswith("\n") else text + "\n")
    except OSError:
        pass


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
    if profile and profile not in component_manager.PROFILE_INFO:
        raise HTTPException(400, f"未知的组件方案：{profile}")
    # Re-probe before each install attempt: a driver may have been installed
    # after the page was opened, and the cached probe would still say "no GPU".
    component_manager.refresh_gpu()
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
    _SETUP_LOG.parent.mkdir(parents=True, exist_ok=True)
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
    try:
        text = _SETUP_LOG.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = text.splitlines()
    return "\n".join(lines[-400:]) + ("\n" if lines else "")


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


def _clean_bass_title(name: str) -> str:
    """Strip a stem suffix such as "song (bass).wav" from the visible title."""
    stem = Path(name).stem
    for _ in range(3):
        before = stem
        stem = re.sub(
            r"[\s._-]*[（(]\s*(?:bass|bassline|贝斯|低音)(?:轨)?\s*[）)]\s*$",
            "",
            stem,
            flags=re.IGNORECASE,
        )
        stem = re.sub(
            r"[\s._-]*(?:bass|bassline|贝斯|低音)(?:轨)?\s*$",
            "",
            stem,
            flags=re.IGNORECASE,
        )
        if stem == before:
            break
    return stem.strip(" ._-") or Path(name).stem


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


def _new_job_id(name: str) -> str:
    base = _project_slug(name)
    candidate = base
    index = 2
    while candidate in JOBS or _project_dir(candidate).exists():
        suffix = f" ({index})"
        candidate = (
            base[: max(1, PROJECT_SLUG_MAX - len(suffix))].rstrip(" .") or base[:1]
        ) + suffix
        index += 1
    return candidate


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
    input_mode: str,
    separate: bool,
    title_override: str | None = None,
    artist: str | None = None,
    source_url: str | None = None,
) -> str:
    name = _normalize_upload_name(file.filename)
    requested_key = _validated_key(key)
    uploaded_bass = input_mode == "bass"
    derived_title = _clean_bass_title(name) if uploaded_bass else Path(name).stem
    title = (title_override or "").strip() or derived_title
    artist = (artist or "").strip() or None
    source_url = (source_url or "").strip() or None
    # Name the folder from the agent-provided "Artist - Title" when available:
    # downloader filenames are often hashes or video ids.
    slug_source = f"{artist} - {title}" if artist else title
    job_id = _new_job_id(slug_source if title_override else name)
    dest, size = await _store_upload(job_id, file, name)
    want_separate = False if uploaded_bass else separate
    requested_model = "uploaded" if uploaded_bass else SEPARATE_MODEL_DEFAULT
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
        separate=want_separate,
        separateModel=requested_model,
        inputMode="stems" if uploaded_bass else "auto",
        createdAt=_now(),
    )
    _append_job_log(
        job_id,
        f"=== job {job_id} ===\n"
        f"upload: {name}\n"
        f"bytes: {size}\n"
        f"title: {title}\n"
        f"artist: {artist or '-'}\n"
        f"source: {source_url or '-'}\n"
        f"input: {'bass stem' if uploaded_bass else 'full mix'}\n"
        f"separate: {want_separate} ({requested_model})\n"
        f"dest: {dest}\n",
    )
    logger.info(
        "job=%s upload name=%s bytes=%s input=%s separate=%s model=%s dest=%s",
        job_id,
        name,
        size,
        input_mode,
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
        input_mode,
        artist,
        source_url,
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
) -> dict[str, str]:
    _require_components()
    want_separate = SEPARATE_DEFAULT
    if separate is not None and separate.strip():
        want_separate = separate.strip().lower() not in {"0", "false", "no", "off"}
    job_id = await _queue_job(
        background_tasks,
        file,
        key,
        input_mode="auto",
        separate=want_separate,
        title_override=title,
        artist=artist,
        source_url=source_url,
    )
    return {"jobId": job_id}


@app.post("/api/transcribe/bass")
async def transcribe_bass(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    key: str | None = Form(None),
    title: str | None = Form(None),
    artist: str | None = Form(None),
    source_url: str | None = Form(None),
) -> dict[str, str]:
    """Accept an already-separated bass stem and skip Demucs entirely."""
    _require_components()
    job_id = await _queue_job(
        background_tasks,
        file,
        key,
        input_mode="bass",
        separate=False,
        title_override=title,
        artist=artist,
        source_url=source_url,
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


@app.delete("/api/trash")
def empty_trash() -> dict[str, Any]:
    """Permanently remove every logically deleted job and its project files."""
    with LOCK:
        ids = [
            job_id
            for job_id, data in JOBS.items()
            if data.get("trashed") and not _drum_task_active(data)
        ]
        for job_id in ids:
            JOBS.pop(job_id, None)
    for job_id in ids:
        d = PROJECTS / job_id
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)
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


@app.post("/api/jobs/{job_id}/drums")
def start_drum_job(
    job_id: str,
    background_tasks: BackgroundTasks,
) -> dict[str, Any]:
    """Start the optional drum-score task for an already completed project."""
    _require_components()
    if not _valid_job_id(job_id):
        raise HTTPException(404, "job not found")
    project = _project_dir(job_id)
    with LOCK:
        data = JOBS.get(job_id)
    if data is None:
        data = _load_job_from_disk(job_id)
    if data is None or not project.is_dir():
        raise HTTPException(404, "job not found")
    if data.get("trashed"):
        raise HTTPException(409, "任务在垃圾桶中，不能生成鼓谱")
    if data.get("status") != "done":
        raise HTTPException(409, "主流程完成后才能生成鼓谱")
    drum = data.get("drum") if isinstance(data.get("drum"), dict) else {}
    drum_status = str(drum.get("status") or "")
    if drum_status in ("queued", "running"):
        raise HTTPException(409, "鼓谱正在生成")
    if (project / "drums.gp").is_file():
        raise HTTPException(409, "鼓谱已生成")
    if _stem_path(project / "stems", "drums") is None:
        raise HTTPException(409, "该项目没有分轨鼓轨，无法生成鼓谱")

    run_id = str(time.time_ns())
    key = _drum_key(job_id)
    with ACTIVE_LOCK:
        CANCEL_EVENTS.pop(key, None)
    shutil.rmtree(project / "drums_work", ignore_errors=True)
    _remove_drum_outputs(project)
    _set_drum(
        job_id,
        runId=run_id,
        status="queued",
        stage="queued",
        progress=0.0,
        detail="排队中",
        error=None,
        stats=None,
        elapsed=None,
        startedAt=_now(),
        peakMemoryMB=None,
        cancelRequested=False,
    )
    _append_job_log(job_id, "=== drum score requested ===")
    logger.info("job=%s drum score requested", job_id)
    background_tasks.add_task(run_drum_job, job_id, run_id)
    with LOCK:
        view = _public_job(job_id, JOBS[job_id])
    return {"jobId": job_id, "drum": view["drum"]}


@app.post("/api/jobs/{job_id}/drums/cancel")
def cancel_drum_job(job_id: str) -> dict[str, Any]:
    """Cancel a queued/running drum-score task without touching the bass score."""
    if not _valid_job_id(job_id):
        raise HTTPException(404, "job not found")
    with LOCK:
        data = JOBS.get(job_id)
    if data is None:
        data = _load_job_from_disk(job_id)
    if data is None:
        raise HTTPException(404, "job not found")
    drum = data.get("drum") if isinstance(data.get("drum"), dict) else {}
    status = str(drum.get("status") or "")
    if status not in ("queued", "running"):
        raise HTTPException(409, f"鼓谱任务未在运行（status={status or 'idle'}）")
    key = _drum_key(job_id)
    _cancel_event(key).set()
    _append_job_log(job_id, "drum score cancel requested by user")
    logger.info("job=%s drum score cancel requested", job_id)
    run_id = drum.get("runId")
    expect_run = str(run_id) if run_id else None
    if status == "queued":
        _set_drum(
            job_id,
            expect_run=expect_run,
            status="cancelled",
            stage="cancelled",
            progress=0.0,
            detail="已取消（排队中）",
            error=None,
            cancelRequested=True,
        )
    else:
        _set_drum(
            job_id,
            expect_run=expect_run,
            cancelRequested=True,
            detail="正在取消…",
        )
        _stop_active_proc(key)
    return {
        "ok": True,
        "id": job_id,
        "status": "cancelled" if status == "queued" else "cancelling",
    }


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


def _export_basename(job_id: str) -> str:
    """Match the uploaded file's name, without its audio extension."""
    with LOCK:
        data = JOBS.get(job_id)
    if data is None:
        data = _load_job_from_disk(job_id)
    data = data or {}
    audio_name = Path(str(data.get("audioName") or "")).name
    stem = Path(audio_name).stem if audio_name else ""
    return stem or str(data.get("title") or job_id)


SCORE_IDS = ("bass", "drums")


def _check_score_id(score_id: str) -> str:
    if score_id not in SCORE_IDS:
        raise HTTPException(404, "score not found")
    return score_id


def _score_gp_path(job_id: str, score_id: str) -> Path:
    project = _proj(job_id)
    edited = project / f"{score_id}.edited.gp"
    if edited.is_file():
        return edited
    return _project_file(job_id, f"{score_id}.gp")


def _score_download_name(job_id: str, score_id: str, ext: str) -> str:
    base = _export_basename(job_id)
    return f"{base}xbass-鼓谱.{ext}" if score_id == "drums" else f"{base}xbass.{ext}"


@app.get("/api/projects/{job_id}/gp")
def get_gp(job_id: str) -> FileResponse:
    return FileResponse(
        _score_gp_path(job_id, "bass"),
        media_type="application/octet-stream",
        filename=_score_download_name(job_id, "bass", "gp"),
    )


@app.put("/api/projects/{job_id}/gp")
async def put_gp(job_id: str, request: Request) -> dict[str, str]:
    body = await request.body()
    if len(body) < 100:
        raise HTTPException(400, "empty gp payload")
    p = _proj(job_id) / "bass.edited.gp"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(body)
    return {"saved": str(p)}


@app.get("/api/projects/{job_id}/alphatex", response_class=PlainTextResponse)
def get_alphatex(job_id: str) -> str:
    return _project_file(job_id, "bass.alphatex").read_text(encoding="utf-8")


@app.get("/api/projects/{job_id}/midi")
def get_midi(job_id: str) -> FileResponse:
    return FileResponse(_project_file(job_id, "bass.mid"), media_type="audio/midi")


@app.get("/api/projects/{job_id}/scores/{score_id}/gp")
def get_score_gp(job_id: str, score_id: str) -> FileResponse:
    score_id = _check_score_id(score_id)
    return FileResponse(
        _score_gp_path(job_id, score_id),
        media_type="application/octet-stream",
        filename=_score_download_name(job_id, score_id, "gp"),
    )


@app.put("/api/projects/{job_id}/scores/{score_id}/gp")
async def put_score_gp(job_id: str, score_id: str, request: Request) -> dict[str, str]:
    score_id = _check_score_id(score_id)
    body = await request.body()
    if len(body) < 100:
        raise HTTPException(400, "empty gp payload")
    p = _proj(job_id) / f"{score_id}.edited.gp"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(body)
    return {"saved": str(p)}


@app.get("/api/projects/{job_id}/scores/{score_id}/alphatex", response_class=PlainTextResponse)
def get_score_alphatex(job_id: str, score_id: str) -> str:
    score_id = _check_score_id(score_id)
    return _project_file(job_id, f"{score_id}.alphatex").read_text(encoding="utf-8")


@app.get("/api/projects/{job_id}/scores/{score_id}/midi")
def get_score_midi(job_id: str, score_id: str) -> FileResponse:
    score_id = _check_score_id(score_id)
    return FileResponse(_project_file(job_id, f"{score_id}.mid"), media_type="audio/midi")


@app.get("/api/projects/{job_id}/scores/{score_id}/stats")
def get_score_stats(job_id: str, score_id: str) -> JSONResponse:
    score_id = _check_score_id(score_id)
    return JSONResponse(_read_json_file(_project_file(job_id, f"{score_id}.stats.json")))


@app.put("/api/projects/{job_id}/meta")
async def put_project_meta(job_id: str, request: Request) -> dict[str, Any]:
    """Store shared song metadata so both scores show the same title/artist."""
    _proj(job_id)
    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, "invalid metadata payload") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "invalid metadata payload")
    with LOCK:
        data = JOBS.get(job_id)
    if data is None:
        data = _load_job_from_disk(job_id)
    if data is None:
        data = {"id": job_id}
        with LOCK:
            JOBS[job_id] = data
    with LOCK:
        job = JOBS.setdefault(job_id, data)
        if "title" in payload:
            job["title"] = str(payload.get("title") or "")[:200]
        if "artist" in payload:
            job["artist"] = str(payload.get("artist") or "")[:200]
        job["metaEditedAt"] = _now()
        job["updatedAt"] = job["metaEditedAt"]
        _persist(job_id)
        return {
            "title": job.get("title") or "",
            "artist": job.get("artist") or "",
            "metaEditedAt": job.get("metaEditedAt"),
        }


@app.get("/api/projects/{job_id}/stems")
def get_stems(job_id: str) -> dict[str, Any]:
    """Available preview tracks for a project (empty for jobs without separation)."""
    with LOCK:
        data = JOBS.get(job_id) or _load_job_from_disk(job_id) or {}
    stems_dir = _proj(job_id) / "stems"
    return {
        "stems": _stems_list(stems_dir) if stems_dir.is_dir() else [],
        "failed": data.get("separationFailed"),
        "model": data.get("separateModel"),
        "separation": data.get("separation"),
    }


@app.get("/api/projects/{job_id}/stems/{name}")
def get_stem(job_id: str, name: str) -> FileResponse:
    """Serve one stem with Range support, so the browser can seek."""
    stems_dir = _proj(job_id) / "stems"
    path = _stem_path(stems_dir, name)
    if path is None:
        raise HTTPException(404, "stem not found")
    media_type = AUDIO_MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")
    return FileResponse(path, media_type=media_type)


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
        raise HTTPException(500, f"cannot open file manager: {exc}") from exc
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
    if _drum_task_active(data):
        raise HTTPException(409, "鼓谱正在生成，请先取消或等待完成")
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
    if _drum_task_active(data):
        raise HTTPException(409, "鼓谱正在生成，请先取消或等待完成")
    if not d.is_dir() and data is None:
        raise HTTPException(404, "project not found")

    with LOCK:
        JOBS.pop(job_id, None)
    if d.is_dir():
        shutil.rmtree(d, ignore_errors=True)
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