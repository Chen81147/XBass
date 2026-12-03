"""XBass local API.

Endpoints:
  POST /api/transcribe          upload audio, start a background job
  GET  /api/jobs/{id}           poll job status
  GET  /api/projects/{id}/gp    download the generated .gp
  PUT  /api/projects/{id}/gp    save an edited .gp from the browser
  GET  /api/projects/{id}/alphatex
  GET  /api/projects/{id}/midi
"""

from __future__ import annotations

import platform
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse

app = FastAPI(title="XBass API", version="0.1.0")

ROOT = Path(__file__).resolve().parents[2]
DATA_INPUT = ROOT / "data" / "input"
DATA_OUTPUT = ROOT / "data" / "output"
PROJECTS = DATA_OUTPUT / "projects"
VENV = ROOT / ".venv"
DETTATO = VENV / "bin" / "dettato"
PYTHON = VENV / "bin" / "python"
NODE = shutil.which("node") or "/Users/cody/opt/node/bin/node"
DEVICE = "mps" if platform.system() == "Darwin" else "cpu"

for p in (DATA_INPUT, DATA_OUTPUT, PROJECTS):
    p.mkdir(parents=True, exist_ok=True)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

JOBS: dict[str, dict[str, Any]] = {}
LOCK = threading.Lock()


def _set(job_id: str, **kwargs: Any) -> None:
    with LOCK:
        JOBS.setdefault(job_id, {}).update(kwargs)


def _run(cmd: list[str], cwd: Path, timeout: int = 1800) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "")[-2000:]
        raise RuntimeError(f"command failed ({proc.returncode}): {' '.join(cmd)}\n{tail}")
    return proc


def run_job(job_id: str, audio: Path, title: str) -> None:
    project = PROJECTS / job_id
    project.mkdir(parents=True, exist_ok=True)
    started = time.time()
    try:
        _set(job_id, status="running", message="分轨/转录中（Dettato）")
        out_dir = project / "dettato"
        _run([str(DETTATO), str(audio), "-o", str(out_dir), "--device", DEVICE], cwd=ROOT)

        mids = sorted(out_dir.glob("*.mid"))
        if not mids:
            raise RuntimeError(f"no MIDI produced in {out_dir}")
        midi = mids[0]
        shutil.copyfile(midi, project / "bass.mid")

        _set(job_id, message="MIDI → alphaTex（贝斯指法）")
        tex = project / "bass.alphatex"
        _run([
            str(PYTHON),
            str(ROOT / "scripts" / "midi_to_alphatex.py"),
            str(midi),
            "-o", str(tex),
            "--track", "electric bass",
            "--title", title,
        ], cwd=ROOT)

        _set(job_id, message="alphaTex → Guitar Pro 7")
        gp = project / "bass.gp"
        _run([
            NODE,
            str(ROOT / "app" / "web" / "scripts" / "alphatex-to-gp7.mjs"),
            str(tex),
            str(gp),
        ], cwd=ROOT / "app" / "web")

        _set(
            job_id,
            status="done",
            message="完成",
            elapsed=round(time.time() - started, 1),
            result={
                "title": title,
                "gp": f"/api/projects/{job_id}/gp",
                "alphatex": f"/api/projects/{job_id}/alphatex",
                "midi": f"/api/projects/{job_id}/midi",
            },
        )
    except Exception as e:  # noqa: BLE001 - job boundary
        _set(job_id, status="error", message="失败", error=str(e)[-4000:], elapsed=round(time.time() - started, 1))


@app.get("/health")
@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "service": "xbass",
        "device": DEVICE,
        "dettato": DETTATO.exists(),
        "node": NODE,
    }


@app.post("/api/transcribe")
async def transcribe(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
) -> dict[str, str]:
    name = Path(file.filename or "audio.wav").name
    suffix = Path(name).suffix.lower()
    if suffix not in {".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".aiff", ".aif"}:
        raise HTTPException(400, f"unsupported audio type: {suffix}")

    job_id = uuid.uuid4().hex[:8]
    dest = DATA_INPUT / f"{job_id}_{name}"
    with dest.open("wb") as f:
        shutil.copyfileobj(file.file, f)

    _set(job_id, status="queued", message="排队中", title=name, created=time.time())
    background_tasks.add_task(run_job, job_id, dest, Path(name).stem)
    return {"jobId": job_id}


@app.get("/api/jobs/{job_id}")
def job(job_id: str) -> dict[str, Any]:
    if job_id not in JOBS:
        raise HTTPException(404, "job not found")
    with LOCK:
        return dict(JOBS[job_id])


JOB_ID_RE = re.compile(r"^[0-9a-f]{8}$")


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