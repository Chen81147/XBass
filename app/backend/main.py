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
import logging
import logging.handlers
import os
import platform
import re
import shutil
import signal
import subprocess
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
from fastapi.responses import FileResponse, PlainTextResponse

app = FastAPI(title="XBass API", version="0.2.0")

ROOT = Path(__file__).resolve().parents[2]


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

DATA_INPUT = ROOT / "data" / "input"
DATA_OUTPUT = ROOT / "data" / "output"
PROJECTS = DATA_OUTPUT / "projects"
LOGS = ROOT / "scripts" / "logs"
VENV = ROOT / ".venv"
DETTATO = VENV / "bin" / "dettato"
PYTHON = VENV / "bin" / "python"
WORKER = ROOT / "scripts" / "dettato_worker.py"
NODE = shutil.which("node") or "node"
DEVICE = os.environ.get("XBASS_DEVICE") or ("mps" if platform.system() == "Darwin" else "cpu")
PROGRESS_PREFIX = "@@XBASS@@"


def _total_ram_gb() -> float:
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

JOB_ID_RE = re.compile(r"^[0-9a-f]{8}$")

JOBS: dict[str, dict[str, Any]] = {}
LOCK = threading.RLock()
JOB_SEMAPHORE = threading.Semaphore(1)  # one Dettato at a time: models are memory-hungry
ACTIVE_PROCS: dict[str, subprocess.Popen[str]] = {}
ACTIVE_LOCK = threading.Lock()
SHUTTING_DOWN = threading.Event()
_TERMINATING = threading.Event()
_PREV_SIGNAL_HANDLERS: dict[int, Any] = {}

STAGE_LABELS = {
    "queued": "排队中",
    "upload": "上传中",
    "audio": "读取音频",
    "load": "加载模型",
    "transcribe": "转录中",
    "save": "写出 MIDI",
    "beat": "检测 BPM",
    "midi": "MIDI → alphaTex",
    "alphatex": "alphaTex → Guitar Pro",
    "gp7": "导出 GP7",
    "done": "完成",
    "error": "失败",
    "interrupted": "已中断",
}

# The stable pipeline shown in the UI. Internal worker stages are folded into
# these groups so the map does not flicker through load/audio/save transitions.
PIPELINE: list[tuple[str, str]] = [
    ("upload", "上传"),
    ("prepare", "准备"),
    ("transcribe", "转录 / 分轨"),
    ("beat", "检测 BPM"),
    ("midi", "指法转谱"),
    ("export", "导出 GP7"),
]

STAGE_GROUPS: dict[str, str] = {
    "queued": "upload",
    "upload": "upload",
    "load": "prepare",
    "audio": "prepare",
    "transcribe": "transcribe",
    "save": "transcribe",
    "beat": "beat",
    "midi": "midi",
    "alphatex": "export",
    "gp7": "export",
}

TERMINAL_STAGES = {"done", "error", "interrupted"}

# Overall progress range for each worker stage. "transcribe" covers the whole
# Dettato pass, including repair/group/drums, and may contain multiple chunks.
STAGE_RANGES: dict[str, tuple[float, float]] = {
    "queued": (0.0, 0.0),
    "upload": (0.0, 3.0),
    "load": (3.0, 8.0),
    "audio": (8.0, 10.0),
    "transcribe": (10.0, 88.0),
    "save": (88.0, 90.0),
    "beat": (90.0, 93.0),
    "midi": (93.0, 96.0),
    "alphatex": (96.0, 98.0),
    "gp7": (98.0, 100.0),
    "done": (100.0, 100.0),
    "error": (100.0, 100.0),
    "interrupted": (100.0, 100.0),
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
                if previous_key and previous_key != next_key:
                    _close_history_entry(history, previous_key, "success", now)

                if stage in TERMINAL_STAGES:
                    status = {
                        "done": "success",
                        "error": "failed",
                        "interrupted": "aborted",
                    }[stage]
                    for key in history:
                        _close_history_entry(history, key, status, now)
                elif next_key:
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


def _overall_progress(stage: str, fraction: float) -> float:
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

    if stage == "transcribe":
        fraction = float(job.get("stageFraction") or 0.0)
        if fraction > 0.02:
            remaining = stage_elapsed * (1.0 - fraction) / fraction
            return max(1.0, remaining + 5.0)
        if audio_seconds > 0:
            # First estimate before the first progress event. Host buffers and
            # chunking are slower than the original 30 s benchmark.
            return max(10.0, audio_seconds * 0.95 + 12.0)
    if progress >= 96.0:
        return 3.0

    started = float(job.get("startedAt") or job.get("createdAt") or now)
    elapsed = max(0.1, now - started)
    return max(5.0, elapsed * (100.0 - progress) / max(progress, 1.0))


GROUP_RANGES: dict[str, tuple[float, float]] = {
    "upload": (0.0, 3.0),
    "prepare": (3.0, 10.0),
    "transcribe": (10.0, 90.0),
    "beat": (90.0, 93.0),
    "midi": (93.0, 96.0),
    "export": (96.0, 100.0),
}


def _derive_stage_status(key: str, job: dict[str, Any]) -> str:
    """Approximate a pipeline map for jobs recorded before stageHistory existed."""
    status = str(job.get("status") or "queued")
    current = STAGE_GROUPS.get(str(job.get("stage") or ""))
    progress = float(job.get("progress") or 0.0)
    lo, hi = GROUP_RANGES[key]
    if status == "done":
        return "success"
    if key == current:
        if status == "error":
            return "failed"
        if status == "interrupted":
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
            if node["status"] == "running":
                lo, hi = GROUP_RANGES[key]
                fraction = (progress - lo) / max(0.1, hi - lo)
                node["fraction"] = round(max(0.0, min(1.0, fraction)) * 100, 1)
        if node["status"] == "running" and key == current and "fraction" not in node:
            fraction = max(0.0, min(1.0, float(job.get("stageFraction") or 0.0)))
            node["fraction"] = round(fraction * 100, 1)
        if str(job.get("status") or "") == "queued" and key == "upload":
            # The HTTP upload has already completed; the job is only waiting
            # for the single worker slot.
            node["status"] = "success"
            node.pop("fraction", None)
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
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _is_worker_pid(pid: int) -> bool:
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


def _recover_jobs() -> None:
    """Reload persisted jobs and turn interrupted runs into a visible state."""
    for path in sorted(PROJECTS.glob("*/job.json")):
        job_id = path.parent.name
        if not JOB_ID_RE.fullmatch(job_id):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        data["id"] = job_id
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
            with LOCK:
                JOBS[job_id] = data
                _persist(job_id)
        else:
            with LOCK:
                JOBS[job_id] = data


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


def _worker_env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    env.setdefault("HF_HOME", str(ROOT / ".cache" / "huggingface"))
    env["PYTHONUNBUFFERED"] = "1"

    # Resolve a relative HF_HOME against the repo root, not app/backend/.env's
    # parent process cwd.
    raw_hf_home = (env.get("HF_HOME") or "").strip()
    env["HF_HOME"] = raw_hf_home or str(ROOT / ".cache" / "huggingface")
    hf_home = Path(env["HF_HOME"]).expanduser()
    if not hf_home.is_absolute():
        hf_home = ROOT / hf_home
    env["HF_HOME"] = str(hf_home)

    # The Hub update check can take ~80 s on this network. Once all four weight
    # repos are cached, keep the worker offline so loading is instant. A fresh
    # machine still goes online and downloads them.
    hub = hf_home / "hub"
    names = ("dettato", "dettato-evidence", "dettato-grouper", "dettato-drums")
    if all((hub / f"models--kobimusic--{name}").is_dir() for name in names):
        env.setdefault("HF_HUB_OFFLINE", "1")
    return env


def _rss_mb(pid: int) -> float | None:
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
        progress = _overall_progress(stage, fraction)
        mem = event.get("mem_mb") or event.get("rss_mb")
        mps = event.get("mps_mb")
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
    env = dict(env or _worker_env())
    jlog.write("$ " + " ".join(cmd))
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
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
                    "可以设置更小的 XBASS_CHUNK_SECONDS 后重试。"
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
    if returncode != 0:
        with LOCK:
            worker_error = JOBS.get(job_id, {}).get("workerError")
        if worker_error:
            raise RuntimeError(str(worker_error))
        raise RuntimeError(f"命令失败（exit {returncode}）：{' '.join(cmd)}")


# --------------------------------------------------------------------------- job runner


def run_job(job_id: str, audio: Path, title: str, key: str | None = None) -> None:
    project = _project_dir(job_id)
    project.mkdir(parents=True, exist_ok=True)
    jlog = JobLog(job_id)
    started = _now()
    try:
        jlog.write(f"queued: {audio.name} ({audio.stat().st_size} bytes)")
        _set(
            job_id,
            status="queued",
            stage="queued",
            stageLabel="排队中",
            progress=0,
            message="排队中（同一时间只处理一个任务）",
            startedAt=started,
        )

        with JOB_SEMAPHORE:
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
                stage="audio",
                stageLabel="读取音频",
                progress=3,
                message="开始处理",
                startedAt=_now(),
            )
            jlog.write("worker slot acquired")
            jlog.write("stage: 转录（Dettato，长音频自动分段）")

            out_dir = project / "dettato"
            _run_stream(
                job_id,
                [
                    str(PYTHON),
                    str(WORKER),
                    str(audio),
                    "--out",
                    str(out_dir),
                    "--device",
                    DEVICE,
                    "--max-rss-mb",
                    str(MAX_WORKER_MB),
                ],
                cwd=ROOT,
                jlog=jlog,
                timeout=int(os.environ.get("XBASS_JOB_TIMEOUT", "7200")),
            )

            mids = sorted(out_dir.glob("*.mid"))
            if not mids:
                raise RuntimeError(f"没有生成 MIDI：{out_dir}")
            midi = mids[0]
            shutil.copyfile(midi, project / "bass.mid")
            jlog.write(f"MIDI: {midi} -> {project / 'bass.mid'}")

            # Detect the real tempo from the original recording. This is local
            # (Beat This!) and must not fail the whole transcription: a failed
            # detection falls back to the tempo stored in the MIDI file.
            _set(
                job_id,
                stage="beat",
                stageLabel=STAGE_LABELS["beat"],
                progress=90,
                detail="分析原曲节拍（Beat This!）",
            )
            jlog.write("stage: 检测 BPM（Beat This!）")
            tempo_file = project / "tempo.json"
            bpm: float | None = None
            try:
                _run_stream(
                    job_id,
                    [
                        str(PYTHON),
                        str(ROOT / "scripts" / "detect_tempo.py"),
                        str(audio),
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
            ]
            if bpm:
                tex_cmd += ["--bpm", f"{bpm:.4f}"]
            if key:
                tex_cmd += ["--key", key]
            _run_stream(job_id, tex_cmd, cwd=ROOT, jlog=jlog)

            # The key is decided inside the converter (the requested one, or
            # the detected original when the UI left it on "auto"). Read it
            # back so the frontend can show and transpose from the real key.
            score_key: str | None = None
            try:
                tex_text = tex.read_text(encoding="utf-8")
                match = re.search(r"\\ks\s+([A-Ga-g](?:#|b)?)", tex_text)
                if match:
                    token = match.group(1)
                    score_key = token[0].upper() + token[1:]
                    _set(job_id, key=score_key)
                    jlog.write(f"key: {score_key} major")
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
                    + (f" · {score_key} 大调" if score_key else "")
                ),
                elapsed=elapsed,
                eta=0,
                result={
                    "title": title,
                    "gp": f"/api/projects/{job_id}/gp",
                    "alphatex": f"/api/projects/{job_id}/alphatex",
                    "midi": f"/api/projects/{job_id}/midi",
                    "bpm": round(bpm, 2) if bpm else None,
                    "key": score_key,
                },
            )
            jlog.write(f"done in {elapsed}s")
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
        jlog.close()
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


# --------------------------------------------------------------------------- endpoints


@app.get("/health")
@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "service": "xbass",
        "device": DEVICE,
        "dettato": DETTATO.exists(),
        "node": NODE,
        "maxWorkerMB": MAX_WORKER_MB,
    }


@app.post("/api/transcribe")
async def transcribe(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    key: str | None = Form(None),
) -> dict[str, str]:
    name = Path(file.filename or "audio.wav").name
    requested_key = (key or "").strip() or None
    if requested_key:
        valid_keys = {
            "C", "G", "D", "A", "E", "B", "F#", "C#", "F", "Bb", "Eb", "Ab",
        }
        if requested_key not in valid_keys:
            raise HTTPException(400, f"unsupported key: {requested_key}")
    # Re-uploading a file that an older job copied into data/input/ carries an
    # 8-hex job prefix; keep the visible title clean.
    name = re.sub(r"^[0-9a-f]{8}_", "", name) or name
    suffix = Path(name).suffix.lower()
    if suffix not in {".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".aiff", ".aif"}:
        raise HTTPException(400, f"unsupported audio type: {suffix}")

    while True:
        job_id = uuid.uuid4().hex[:8]
        if job_id not in JOBS and not _project_dir(job_id).exists():
            break

    dest = DATA_INPUT / f"{job_id}_{name}"
    size = 0
    with dest.open("wb") as f:
        while chunk := await file.read(1024 * 1024):
            f.write(chunk)
            size += len(chunk)
    await file.close()
    if size == 0:
        try:
            dest.unlink()
        except OSError:
            pass
        raise HTTPException(400, "empty audio file")

    project = _project_dir(job_id)
    project.mkdir(parents=True, exist_ok=True)
    created = _now()
    _set(
        job_id,
        status="queued",
        stage="queued",
        stageLabel="排队中",
        progress=0,
        message="排队中",
        title=Path(name).stem,
        audioName=name,
        audioBytes=size,
        requestedKey=requested_key,
        createdAt=created,
    )
    _append_job_log(
        job_id,
        f"=== job {job_id} ===\n"
        f"upload: {name}\n"
        f"bytes: {size}\n"
        f"dest: {dest}\n",
    )
    logger.info("job=%s upload name=%s bytes=%s dest=%s", job_id, name, size, dest)
    background_tasks.add_task(run_job, job_id, dest, Path(name).stem, requested_key)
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
        ids = [job_id for job_id, data in JOBS.items() if data.get("trashed")]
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
    if not JOB_ID_RE.fullmatch(job_id):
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
    if not JOB_ID_RE.fullmatch(job_id):
        raise HTTPException(404, "job not found")
    path = _project_dir(job_id) / "job.log"
    if not path.is_file():
        raise HTTPException(404, "log not found")
    lines = path.read_text(encoding="utf-8").splitlines()
    return "\n".join(lines[-tail:])


# --------------------------------------------------------------------------- project files


def _proj(job_id: str) -> Path:
    if not JOB_ID_RE.fullmatch(job_id):
        raise HTTPException(404, "project not found")
    return PROJECTS / job_id


def _project_file(job_id: str, name: str) -> Path:
    p = _proj(job_id) / name
    if not p.is_file():
        raise HTTPException(404, f"{name} not found")
    return p


@app.get("/api/projects/{job_id}/gp")
def get_gp(job_id: str) -> FileResponse:
    edited = PROJECTS / job_id / "bass.edited.gp"
    path = edited if edited.is_file() else _project_file(job_id, "bass.gp")
    return FileResponse(path, media_type="application/octet-stream", filename=f"{job_id}.gp")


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
    if d.is_dir():
        shutil.rmtree(d, ignore_errors=True)
    logger.info("job=%s deleted", job_id)
    return {"deleted": job_id}