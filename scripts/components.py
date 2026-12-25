#!/usr/bin/env python3
"""Download and install the optional runtime components for packaged XBass.

The slim release ships only the Python runtime, the web UI and the core
backend.  Torch, the separation/transcription models, Node and ffmpeg are
installed into the per-user ``XBASS_HOME`` directory on first launch.

Source checkouts keep using ``.venv`` and are not affected: when ``XBASS_HOME``
is unset this module reports ``packaged = False`` and ``ready = True``.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
HOME = Path(os.environ.get("XBASS_HOME") or ROOT).expanduser()
PYTHON_DIR = HOME / "python"
PYTHON_MARKER = PYTHON_DIR / ".xbass-ready"
BIN_DIR = HOME / "bin"
MODELS = HOME / "models" / "huggingface"
CACHE = HOME / "cache" / "downloads"
PIP_TMP = HOME / "cache" / "pip-tmp"
STATE_FILE = HOME / "components.json"

def _xbass_version() -> str:
    try:
        data = json.loads((ROOT / "app" / "web" / "package.json").read_text("utf-8"))
        version = str(data.get("version") or "").strip()
    except Exception:  # noqa: BLE001 - user-agent is best-effort
        version = ""
    return version or "0.0.0"


USER_AGENT = f"XBass/{_xbass_version()} (+https://gitee.com/)"

DEFAULT_PIP_INDEX = "https://mirrors.ustc.edu.cn/pypi/simple"
FALLBACK_PIP_INDEX = "https://pypi.org/simple"
# Domestic PyPI mirrors, fastest first.  Measured from the same machine that
# reported a frozen first-run install: Aliyun served wheels at ~120 KB/s while
# USTC / TUNA / Huawei / Tencent served the identical files at 12–30 MB/s.
# ``XBASS_PIP_INDEX`` still wins; the rest are retry fallbacks in this order.
# The official index is only a last resort (abroad it is the fast one, in China
# it is usually the slowest), so it must stay out of the normal retry shortlist.
CN_PIP_INDEXES = [
    "https://mirrors.ustc.edu.cn/pypi/simple",
    "https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple",
    "https://mirrors.huaweicloud.com/repository/pypi/simple",
    "https://mirrors.cloud.tencent.com/pypi/simple",
    "https://mirrors.aliyun.com/pypi/simple",
]
PIP_INDEXES = CN_PIP_INDEXES + [FALLBACK_PIP_INDEX]
VERIFY_TOKEN = "xbass-components-ok"

# Model and Node archives are fetched over several Range requests at once: the
# mirrors throttle a single connection enough that the 280MB model download
# dominated the first run.  Small files stay single-stream (a range probe and
# eight connections would cost more than they save).
MIN_SEGMENTED_BYTES = 8 * 1024 * 1024
MIN_SEGMENT_BYTES = 3 * 1024 * 1024


def _download_threads() -> int:
    raw = (os.environ.get("XBASS_DOWNLOAD_THREADS") or "").strip()
    try:
        value = int(raw) if raw else 8
    except ValueError:
        value = 8
    return max(1, min(16, value))


MAX_DOWNLOAD_THREADS = _download_threads()


def _no_window() -> dict[str, Any]:
    """Keep console children invisible when the backend runs under pythonw."""
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def packaged_mode() -> bool:
    return bool((os.environ.get("XBASS_HOME") or "").strip())


def target_key() -> str:
    system = platform.system()
    machine = platform.machine().lower()
    if system == "Darwin" and machine in {"arm64", "aarch64"}:
        return "mac-arm64"
    if os.name == "nt":
        return "win-x64"
    return f"{system.lower()}-{machine}"


# Pinned model snapshots.  The hashes are the SHA256 of the materialized files,
# matching what ``scripts/fetch_models.py --materialize`` produces.
MODEL_REPOS: list[dict[str, Any]] = [
    {
        "name": "models--kobimusic--dettato",
        "repo": "kobimusic/dettato",
        "revision": "a0d1e354d282c4ed458b83b287065587979b053e",
        "files": [
            {
                "path": "config.json",
                "size": 915,
                "sha256": "d56621d0485d9372c96a5a49279217bed7848b3a6c0290af44caf9f63facb0ff",
            },
            {
                "path": "model.safetensors",
                "size": 61227952,
                "sha256": "696d22c5341c6e3df1bdb5670cb7945b65aa36f06811dfa5dfe73dc06cd53be5",
            },
        ],
    },
    {
        "name": "models--kobimusic--dettato-evidence",
        "repo": "kobimusic/dettato-evidence",
        "revision": "5633f28ee330a48bc31bdd3f9f98bb1a71206141",
        "files": [
            {
                "path": "config.json",
                "size": 251,
                "sha256": "5052292c6442556ffc86a849842b227f8a78a31580caa69b63057b2462c769cd",
            },
            {
                "path": "model.safetensors",
                "size": 19731388,
                "sha256": "25f06767a6ad72a9d409701b11ae500bd54622b3d7ddde8dd51152a148a3833a",
            },
        ],
    },
    {
        "name": "models--kobimusic--dettato-grouper",
        "repo": "kobimusic/dettato-grouper",
        "revision": "5a94cea2329f53228d7bcf1fd6a9f8d9778cc75b",
        "files": [
            {
                "path": "config.json",
                "size": 2229,
                "sha256": "025e37426753b3b6b648d905d004bad94d4bce49f81511d7125fc37dd468e667",
            },
            {
                "path": "model.safetensors",
                "size": 11603972,
                "sha256": "4d46f18dc59201d4392b5ee31a3e0640ea89268cf1fa7b8b087dcd910193e07c",
            },
        ],
    },
    {
        "name": "models--kobimusic--dettato-drums",
        "repo": "kobimusic/dettato-drums",
        "revision": "97801f2328e32e4c87b12586aa81121f62cacacb",
        "files": [
            {
                "path": "config.json",
                "size": 1539,
                "sha256": "99e1e546a015c9527cde1e58d52e0a6f00ba41f375c685604abd54dd4a0b61e2",
            },
            {
                "path": "model.safetensors",
                "size": 20195244,
                "sha256": "fbdf6243f721dc2e445270671a9361104028d331b6b9d4641ce24102cdef9613",
            },
        ],
    },
    {
        "name": "models--adefossez--HTDemucs",
        "repo": "adefossez/HTDemucs",
        "revision": "cbc8a9b1a87023b7fd74e7b3412e6321c0eab003",
        "files": [
            {
                "path": "955717e8.safetensors",
                "size": 84025440,
                "sha256": "d9fa14133cfcc034a6758923bb3a8ca9f8dfd0b582134643bbf83f72c17576dd",
            },
            {
                "path": "htdemucs.yaml",
                "size": 21,
                "sha256": "239c445d0b14454d541ad8bd9bb271c9e536d267e8a4625208744cbb2e7bb66c",
            },
        ],
    },
    {
        "name": "models--MuScriptor--assets",
        "repo": "MuScriptor/assets",
        "revision": "d5a717bd2adc31ff3c552f85f7293e6781bfbdde",
        "files": [
            {
                "path": "beat_this-final0.ckpt",
                "size": 81058141,
                "sha256": "8c328b45f59d8dd3dff219253ff6a8d6482be57d0133a29140e2febbf8eb8331",
            },
        ],
    },
]

MODEL_BYTES = sum(f["size"] for repo in MODEL_REPOS for f in repo["files"])

# Node is only needed for the GP7 export.  Reusing the official binaries keeps
# the slim payload under 100MB and behaves the same on macOS and Windows.
NODE_VERSION = "22.23.5"
NODE_SPECS = {
    "mac-arm64": {
        "name": f"node-v{NODE_VERSION}-darwin-arm64.tar.gz",
        "url": f"https://npmmirror.com/mirrors/node/v{NODE_VERSION}/node-v{NODE_VERSION}-darwin-arm64.tar.gz",
        "size": 50004868,
        "sha256": "e7131995759b61a0170b646010d2ad35a5d37b4cb0d471f3e8317eac6f742f3d",
        "member": f"node-v{NODE_VERSION}-darwin-arm64/bin/node",
        "exe": "node",
    },
    "win-x64": {
        "name": f"node-v{NODE_VERSION}-win-x64.zip",
        "url": f"https://npmmirror.com/mirrors/node/v{NODE_VERSION}/node-v{NODE_VERSION}-win-x64.zip",
        "size": 35630346,
        "sha256": "4a191082e9706866830379d577d2cc8a50c776fcd9436a8d061b063ed0d9a0e3",
        "member": f"node-v{NODE_VERSION}-win-x64/node.exe",
        "exe": "node.exe",
    },
}

FFMPEG_PACKAGE = "imageio-ffmpeg==0.8.2"

PACKAGES_COMMON = [
    "demucs==4.1.0",
    "beat-this==1.1.0",
    "soundfile==0.14.0",
    "soxr==1.2.0",
    "lameenc==1.9.0",
    "pretty_midi==0.2.11.post0",
    "numpy==2.4.6",
    "scipy==1.17.1",
    "huggingface_hub==2.5.0",
    "safetensors==0.8.0",
]

TORCH_TARGETS = {
    "mac-arm64": {
        "packages": ["torch==2.15.0", "torchaudio==2.11.1"],
        "find_links": [],
    },
    "win-x64:cpu": {
        "packages": ["torch==2.15.0", "torchaudio==2.11.0"],
        "find_links": [],
    },
    "win-x64:cuda": {
        "packages": ["torch==2.15.0+cu132", "torchaudio==2.11.0"],
        # Official index first: the 2.1 GB CUDA wheel came down at ~1 MB/s there
        # while the Aliyun mirror peaked at ~130 KB/s.  ``XBASS_TORCH_MIRROR``
        # still wins when it is set.
        "find_links": [
            os.environ.get("XBASS_TORCH_MIRROR", "https://download.pytorch.org/whl/cu132"),
            "https://mirrors.aliyun.com/pytorch-wheels/cu132",
        ],
    },
}

REQUIRED_PACKAGE_DIRS = [
    "torch",
    "torchaudio",
    "demucs",
    "beat_this",
    "soundfile",
    "soxr",
    "lameenc",
    "pretty_midi",
    "numpy",
    "scipy",
    "huggingface_hub",
    "safetensors",
]

PROFILE_INFO = {
    "mps": {
        "label": "Apple Silicon",
        "pythonBytes": 138_527_954,
        "downloadBytes": 138_527_954 + 60_000_000 + MODEL_BYTES + 50_000_868 + 30_000_000,
        "requiredBytes": 3 * 1024**3,
    },
    "cpu": {
        "label": "CPU 兼容模式",
        "pythonBytes": 126_720_349,
        "downloadBytes": 126_720_349 + 80_000_000 + MODEL_BYTES + 35_630_346 + 40_000_000,
        "requiredBytes": 4 * 1024**3,
    },
    "cuda": {
        "label": "NVIDIA CUDA 加速",
        "pythonBytes": 2_108_257_640,
        "downloadBytes": 2_108_257_640 + 80_000_000 + MODEL_BYTES + 35_630_346 + 40_000_000,
        "requiredBytes": 10 * 1024**3,
    },
}

Progress = Callable[..., None] | None
Log = Callable[[str], None] | None


def _log(message: str, log: Log = None) -> None:
    text = str(message).rstrip()
    if log:
        log(text)
    else:
        print(text, flush=True)


def _tty(stream: Any) -> bool:
    """True only for a real terminal.

    The packaged app runs the installer under ``pythonw.exe``, where ``sys.stderr``
    is ``None``; calling ``.isatty()`` on it raised AttributeError mid-download.
    """
    try:
        return bool(stream) and stream.isatty()
    except (AttributeError, ValueError, OSError):
        return False


def _free_bytes() -> int:
    path = HOME
    while not path.exists() and path != path.parent:
        path = path.parent
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return 0


def _state() -> dict[str, Any]:
    try:
        data = json.loads(STATE_FILE.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _write_state(data: dict[str, Any]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
    tmp.replace(STATE_FILE)


def _module_present(root: Path, name: str) -> bool:
    """True when ``name`` is installed as a package dir *or* a single-file module.

    Several pinned wheels ship as one file instead of a directory: on Windows
    ``lameenc`` lands as ``lameenc.cp311-win_amd64.pyd`` and ``soundfile`` as
    ``soundfile.py`` (same story with ``.so`` on macOS).  Checking ``is_dir()``
    alone made a perfectly fine install fail at the very last step with
    "组件校验失败：推理引擎与音频依赖" even though the import check had passed.
    """
    if (root / name).is_dir() or (root / f"{name}.py").is_file():
        return True
    try:
        return any(p.suffix in {".pyd", ".so"} for p in root.glob(f"{name}*"))
    except OSError:
        return False


def python_ready() -> bool:
    return PYTHON_MARKER.is_file() and all(
        _module_present(PYTHON_DIR, name) for name in REQUIRED_PACKAGE_DIRS
    )


def _write_ref(repo: dict[str, Any], root: Path) -> None:
    """Write ``refs/main`` exactly the way huggingface_hub reads it back.

    ``hf_hub_download`` does ``open(ref).read()`` and uses the result verbatim as
    the commit hash.  ``write_text(revision + "\n")`` looked harmless but text
    mode turns that ``\\n`` into CRLF on Windows, so the lookup built a snapshot
    path containing ``\\r\\n``: the cached weights were never found, every job
    did a Hub HEAD call, and with ``HF_HUB_OFFLINE=1`` set by the worker the job
    died with ``LocalEntryNotFoundError`` right after separation.
    """
    refs = root / "hub" / repo["name"] / "refs"
    refs.mkdir(parents=True, exist_ok=True)
    (refs / "main").write_bytes(str(repo["revision"]).encode("utf-8"))


def _repair_refs() -> None:
    """Fix ``refs/main`` files written by older builds (trailing CRLF).

    Runs without a reinstall: the weights are on disk and byte-correct, only the
    ref file was wrong, so rewriting it makes the existing cache usable again.
    """
    for root in (MODELS, ROOT / "models" / "huggingface"):
        for repo in MODEL_REPOS:
            path = root / "hub" / repo["name"] / "refs" / "main"
            if not path.is_file():
                continue
            try:
                current = path.read_bytes()
            except OSError:
                continue
            wanted = str(repo["revision"]).encode("utf-8")
            if current.strip() == wanted and current != wanted:
                try:
                    path.write_bytes(wanted)
                except OSError:
                    pass


def model_ready() -> bool:
    _repair_refs()
    for root in (MODELS, ROOT / "models" / "huggingface"):
        ok = True
        for repo in MODEL_REPOS:
            snap = root / "hub" / repo["name"] / "snapshots" / repo["revision"]
            for file in repo["files"]:
                path = snap / file["path"]
                if not path.is_file() or path.stat().st_size != file["size"]:
                    ok = False
                    break
            if not ok:
                break
        if ok:
            return True
    return False


def _bundled_tool(name: str) -> bool:
    exe = f"{name}.exe" if os.name == "nt" else name
    return (ROOT / "bin" / exe).is_file()


def node_ready() -> bool:
    spec = NODE_SPECS.get(target_key())
    return bool(
        (spec and (BIN_DIR / spec["exe"]).is_file()) or _bundled_tool("node")
    )


def ffmpeg_ready() -> bool:
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    return (BIN_DIR / exe).is_file() or _bundled_tool("ffmpeg")


def tools_ready() -> bool:
    return node_ready() and ffmpeg_ready()


def _bundled_python_ready() -> bool:
    """Offline builds put the heavy packages next to the bundled interpreter."""
    if not packaged_mode():
        return False
    try:
        site = Path(sysconfig.get_paths()["purelib"])
    except Exception:  # noqa: BLE001
        return False
    return all(_module_present(site, name) for name in REQUIRED_PACKAGE_DIRS)


def python_component_ready() -> bool:
    return python_ready() or _bundled_python_ready()


def ready() -> bool:
    if not packaged_mode():
        return True
    return python_component_ready() and model_ready() and tools_ready()


def env() -> dict[str, str]:
    """Environment additions for the backend and its workers."""
    if not packaged_mode():
        return {}
    updates: dict[str, str] = {"HF_HOME": str(MODELS)}
    path = os.environ.get("PATH", "")
    updates["PATH"] = str(BIN_DIR) + (os.pathsep + path if path else "")
    if not _bundled_python_ready():
        py_path = os.environ.get("PYTHONPATH", "")
        updates["PYTHONPATH"] = str(PYTHON_DIR) + (os.pathsep + py_path if py_path else "")
    return updates


def tool_path(name: str) -> str | None:
    exe = f"{name}.exe" if os.name == "nt" else name
    candidate = BIN_DIR / exe
    if candidate.is_file():
        return str(candidate)
    return shutil.which(name)


_GPU_NAMES: list[str] | None = None


def nvidia_gpu_names() -> list[str]:
    """Return the NVIDIA GPUs reported by ``nvidia-smi -L``.

    ``shutil.which("nvidia-smi")`` alone is not enough: driver leftovers and
    hybrid laptops keep the tool on PATH while it reports no usable device.
    The result is cached because ``/api/setup/status`` is polled roughly once a
    second and each spawn flashes a console window on Windows.
    """
    global _GPU_NAMES
    if _GPU_NAMES is not None:
        return list(_GPU_NAMES)
    names: list[str] = []
    exe = shutil.which("nvidia-smi")
    if exe:
        try:
            out = subprocess.run(
                [exe, "-L"],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=8,
                **_no_window(),
            )
            if out.returncode == 0:
                for line in (out.stdout or "").splitlines():
                    line = line.strip()
                    if line.startswith("GPU ") and ":" in line:
                        names.append(line)
        except Exception:  # noqa: BLE001 - missing driver is not an error here
            names = []
    _GPU_NAMES = names
    return list(names)


def refresh_gpu() -> list[str]:
    """Re-probe ``nvidia-smi`` (cached results go stale after a driver install)."""
    global _GPU_NAMES
    _GPU_NAMES = None
    return nvidia_gpu_names()


def nvidia_ready() -> bool:
    return bool(nvidia_gpu_names())


def gpu_info() -> dict[str, Any]:
    names = nvidia_gpu_names()
    clean = []
    for name in names:
        text = name.split(":", 1)[1].strip() if name.startswith("GPU ") else name
        if "(UUID:" in text:
            text = text.split("(UUID:")[0].strip()
        clean.append(text)
    return {
        "detected": bool(names),
        "names": clean,
        "nvidiaSmi": shutil.which("nvidia-smi"),
    }


def detect_profile() -> str:
    override = (os.environ.get("XBASS_COMPONENT_PROFILE") or "").strip()
    if override in PROFILE_INFO:
        return override
    if platform.system() == "Darwin":
        return "mps"
    if os.name == "nt" and nvidia_gpu_names():
        return "cuda"
    return "cpu"


def available_profiles() -> list[dict[str, Any]]:
    target = target_key()
    default = detect_profile()
    if target == "mac-arm64":
        ids = [{"id": "mps", "available": True, "reason": ""}]
    elif target == "win-x64":
        gpu = nvidia_ready()
        ids = [
            {
                "id": "cuda",
                "available": gpu,
                "reason": "" if gpu else "未检测到 NVIDIA 显卡或驱动",
            },
            {"id": "cpu", "available": True, "reason": ""},
        ]
    else:
        ids = [{"id": "cpu", "available": True, "reason": ""}]
    return [
        {
            **item,
            "label": PROFILE_INFO[item["id"]]["label"],
            "downloadBytes": PROFILE_INFO[item["id"]]["downloadBytes"],
            "requiredBytes": PROFILE_INFO[item["id"]]["requiredBytes"],
            "recommended": item["id"] == default,
        }
        for item in ids
    ]


def _component_status() -> list[dict[str, Any]]:
    spec = NODE_SPECS.get(target_key())
    return [
        {
            "key": "python",
            "label": "推理引擎与音频依赖",
            "ready": python_component_ready(),
            "bytes": 0,
        },
        {"key": "models", "label": "分轨、转录与测速模型", "ready": model_ready(), "bytes": MODEL_BYTES},
        {
            "key": "node",
            "label": "GP 导出组件 (Node)",
            "ready": node_ready(),
            "bytes": spec["size"] if spec else 0,
        },
        {"key": "ffmpeg", "label": "音频解码器 (ffmpeg)", "ready": ffmpeg_ready(), "bytes": 39_000_000},
    ]


def status(profile: str | None = None) -> dict[str, Any]:
    if not packaged_mode():
        return {
            "packaged": False,
            "ready": True,
            "running": False,
            "profile": "dev",
            "profiles": [],
            "components": [],
            "progress": 100,
            "phase": "dev",
            "detail": "开发模式",
        }
    chosen = profile or _state().get("profile") or detect_profile()
    if chosen not in PROFILE_INFO:
        chosen = detect_profile()
    if chosen == "cuda" and not nvidia_ready():
        # Never advertise (or pre-select) a profile this machine cannot use.
        chosen = "cpu"
    info = PROFILE_INFO[chosen]
    free = _free_bytes()
    components = _component_status()
    is_ready = ready()
    return {
        "packaged": True,
        "ready": is_ready,
        "running": False,
        "platform": target_key(),
        "profile": chosen,
        "profiles": available_profiles(),
        "gpu": gpu_info(),
        "components": components,
        "progress": 100 if is_ready else 0,
        "phase": "ready" if is_ready else "welcome",
        "detail": "准备完成" if is_ready else "首次启动需要准备本地组件",
        "freeBytes": free,
        "requiredBytes": info["requiredBytes"],
        "downloadBytes": info["downloadBytes"],
    }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _request_headers(url: str) -> dict[str, str]:
    headers = {"User-Agent": USER_AGENT}
    token = (os.environ.get("HF_TOKEN") or "").strip()
    if token and ("huggingface" in url or "hf-mirror" in url):
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _download_detail(label: str, done: int, total: int, speed: int) -> str:
    text = f"{label or '下载'} · 已下载 {_size(done)} / {_size(total)}"
    if speed >= 16 * 1024:
        text += f" · {_size(speed)}/s"
    return text


def _probe_range(url: str) -> bool:
    """True when the server answers a one-byte ranged request with 206."""
    headers = _request_headers(url)
    headers["Range"] = "bytes=0-0"
    try:
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status == 206 and "bytes" in (
                response.headers.get("Content-Range") or ""
            )
    except Exception:  # noqa: BLE001 - a probe failure just means "single stream"
        return False


def _download_segmented(
    url: str,
    part: Path,
    size: int,
    *,
    label: str = "",
    progress: Progress = None,
    cancel: threading.Event | None = None,
) -> None:
    """Fetch ``size`` bytes over several Range requests at once.

    Model and Node downloads are large and single-stream throughput to the
    mirrors is ~1/4 of a parallel fetch, which is most of the first-run wait.
    Each worker owns one contiguous range, writes it at its own offset via a
    private file handle and reports into a shared counter, so the UI keeps a
    single aggregated "downloaded / total" line.
    """
    part.unlink(missing_ok=True)
    part.parent.mkdir(parents=True, exist_ok=True)
    with part.open("wb") as fh:
        fh.truncate(size)

    workers = min(
        MAX_DOWNLOAD_THREADS, max(1, size // MIN_SEGMENT_BYTES)
    )
    span = size // workers
    ranges: list[tuple[int, int]] = []
    start = 0
    for index in range(workers):
        end = size - 1 if index == workers - 1 else start + span - 1
        ranges.append((start, end))
        start = end + 1

    counter = [0]
    lock = threading.Lock()
    errors: list[BaseException] = []

    def worker(begin: int, end: int) -> None:
        pos = begin
        failed = 0
        while pos <= end:
            if cancel and cancel.is_set():
                return
            headers = _request_headers(url)
            headers["Range"] = f"bytes={pos}-{end}"
            progressed = False
            try:
                request = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(request, timeout=60) as response:
                    if response.status != 206:
                        raise RuntimeError("服务器不支持分段下载")
                    with part.open("r+b") as fh:
                        fh.seek(pos)
                        while pos <= end:
                            if cancel and cancel.is_set():
                                return
                            chunk = response.read(min(256 * 1024, end - pos + 1))
                            if not chunk:
                                break
                            fh.write(chunk)
                            pos += len(chunk)
                            progressed = True
                            with lock:
                                counter[0] += len(chunk)
            except Exception as exc:  # noqa: BLE001 - retried below
                if cancel and cancel.is_set():
                    return
                failed += 1
                if failed >= 4:
                    with lock:
                        errors.append(exc)
                    return
                time.sleep(min(2.0, 0.4 * failed))
                continue
            if progressed:
                failed = 0

    threads = [
        threading.Thread(target=worker, args=pair, daemon=True)
        for pair in ranges
    ]
    for thread in threads:
        thread.start()

    meter = _SpeedMeter()
    while any(thread.is_alive() for thread in threads):
        if cancel and cancel.is_set():
            raise RuntimeError("安装已取消")
        done = min(size, counter[0])
        speed = meter.update(done)
        if progress:
            progress(
                bytes=done,
                totalBytes=size,
                speed=speed,
                detail=_download_detail(label, done, size, speed),
            )
        time.sleep(0.35)
    for thread in threads:
        thread.join()
    if errors:
        raise RuntimeError(f"{label or part.name}: 分段下载失败（{errors[0]}）")
    if counter[0] != size:
        raise RuntimeError(
            f"{label or part.name}: 分段下载不完整（{counter[0]} != {size}）"
        )
    if progress:
        progress(
            bytes=size,
            totalBytes=size,
            speed=0,
            detail=_download_detail(label, size, size, 0),
        )


def _download(
    url: str,
    dest: Path,
    *,
    size: int | None = None,
    sha256: str | None = None,
    label: str = "",
    progress: Progress = None,
    cancel: threading.Event | None = None,
) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    if dest.is_file() and (size is None or dest.stat().st_size == size):
        if not sha256 or _sha256(dest) == sha256:
            return

    if size and size >= MIN_SEGMENTED_BYTES and _probe_range(url):
        try:
            _download_segmented(
                url,
                part,
                size,
                label=label,
                progress=progress,
                cancel=cancel,
            )
        except RuntimeError:
            if cancel and cancel.is_set():
                part.unlink(missing_ok=True)
                raise
            part.unlink(missing_ok=True)
            # Fall back to one stream rather than failing the whole install.
        else:
            if sha256:
                actual = _sha256(part)
                if actual != sha256:
                    part.unlink(missing_ok=True)
                    raise RuntimeError(f"{label or dest.name}: SHA256 校验失败")
            part.replace(dest)
            return

    done = part.stat().st_size if part.is_file() else 0
    headers = _request_headers(url)
    if size and done >= size:
        part.unlink(missing_ok=True)
        done = 0
    if done:
        headers["Range"] = f"bytes={done}-"
    request = urllib.request.Request(url, headers=headers)
    try:
        response = urllib.request.urlopen(request, timeout=60)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise RuntimeError(
                f"{label or url} 需要 Hugging Face 授权，请设置 HF_TOKEN 后重试"
            ) from exc
        raise
    with response:
        if done and response.status != 206:
            done = 0
        total = size or done + int(response.headers.get("Content-Length") or 0)
        mode = "ab" if done else "wb"
        meter = _SpeedMeter()
        with part.open(mode) as fh:
            while True:
                if cancel and cancel.is_set():
                    raise RuntimeError("安装已取消")
                # 256 KB keeps the UI updating a couple of times per second even
                # on a ~300 KB/s link, without measurable throughput cost.
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                fh.write(chunk)
                done += len(chunk)
                if progress:
                    speed = meter.update(done)
                    progress(
                        bytes=done,
                        totalBytes=total,
                        speed=speed,
                        detail=_download_detail(label or dest.name, done, total, speed),
                    )
                elif _tty(sys.stderr):
                    print(f"\r    {done // (1024 * 1024)} / {total // (1024 * 1024)} MB", end="", flush=True)
    if size and part.stat().st_size != size:
        raise RuntimeError(f"{label or dest.name}: 大小不匹配（{part.stat().st_size} != {size}）")
    if sha256:
        actual = _sha256(part)
        if actual != sha256:
            part.unlink(missing_ok=True)
            raise RuntimeError(f"{label or dest.name}: SHA256 校验失败")
    part.replace(dest)


def _dir_bytes(path: Path) -> int:
    total = 0
    try:
        for root, _dirs, files in os.walk(path):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(root, name))
                except OSError:
                    pass
    except OSError:
        pass
    return total


def _size(value: int) -> str:
    if value >= 1024**3:
        return f"{value / 1024**3:.1f} GB"
    if value >= 1024**2:
        return f"{value / 1024**2:.0f} MB"
    if value >= 1024:
        return f"{value / 1024:.0f} KB"
    return f"{max(0, value)} B"


class _SpeedMeter:
    """Rolling download speed in bytes/s over a short window.

    A single-run delta (the previous approach) flipped between 0 and 60 MB/s
    because directory scans do not land on evenly spaced samples; the window
    smooths that out into a number that scrolls at a readable rate.
    """

    def __init__(self, window: float = 3.0) -> None:
        self.window = window
        self._samples: list[tuple[float, int]] = []

    def update(self, value: int) -> int:
        now = time.monotonic()
        self._samples.append((now, value))
        while len(self._samples) > 2 and now - self._samples[0][0] > self.window:
            self._samples.pop(0)
        if len(self._samples) < 2:
            return 0
        first_t, first_v = self._samples[0]
        return max(0, int((value - first_v) / max(0.2, now - first_t)))


def _watch_pip_bytes(
    stop: threading.Event,
    target: Path,
    pip_tmp: Path,
    base: int,
    estimate: int,
    span: tuple[float, float],
    phase: str,
    label: str,
    progress: Progress,
    log: Log = None,
    state: dict[str, Any] | None = None,
) -> None:
    """Report byte progress while pip downloads.

    pip streams every wheel into a temporary file and only unpacks into
    ``--target`` once all downloads are done, so neither ``--target`` nor the
    HTTP cache moves during the download itself — with the old version the UI
    sat at 8% / "0 MB" for the whole 2.1 GB torch fetch.  ``TEMP`` is pointed at
    ``PIP_TMP``, so that directory is the one that actually grows.  It is also
    cheap to scan; ``--target`` holds ~90k files and is re-measured on a timer.
    """
    lo, hi = span
    meter = _SpeedMeter()
    high = 0
    target_now = 0
    next_target_scan = 0.0
    failures = 0
    while not stop.wait(0.5):
        # A watcher that dies takes the whole progress bar with it (the UI then
        # sits at the phase start forever), so every iteration is guarded.
        try:
            now = time.monotonic()
            tmp_now = _dir_bytes(pip_tmp)
            if now >= next_target_scan:
                target_now = max(0, _dir_bytes(target) - base)
                next_target_scan = now + (6.0 if tmp_now else 2.0)
            current = max(target_now, tmp_now, high)
            high = current
            speed = meter.update(current)
            # The byte total covers wheels *and* what pip unpacks into ``--target``,
            # and unpacked torch is several times its wheel, so any pre-computed
            # estimate is eventually exceeded.  Clamping hard made the bar freeze at
            # the phase ceiling and the text read "342 MB / 约 178 MB"; instead let
            # the bar creep asymptotically once the estimate is passed.
            if not estimate:
                frac = 0.0
            elif current <= estimate:
                frac = current / estimate
            else:
                frac = 0.94 + 0.04 * (1.0 - estimate / current)
            frac = min(1.0, frac)
            if current:
                detail = f"{label} · 已写入 {_size(current)}"
                if estimate and current <= estimate:
                    detail += f" / 约 {_size(estimate)}"
                if speed >= 16 * 1024:
                    detail += f" · {_size(speed)}/s"
                elif target_now > tmp_now:
                    detail += " · 正在解压安装"
            else:
                detail = f"{label} · 正在解析依赖…"
            if state is not None:
                state["bytes_at"] = now
            progress(
                phase=phase,
                progress=round(lo + (hi - lo) * frac, 1),
                detail=detail,
                bytes=current,
                totalBytes=estimate,
                speed=speed,
            )
        except Exception as exc:  # noqa: BLE001 - never lose progress silently
            _log(f"进度统计失败：{exc}", log)
            return


def _pip_install(
    packages: list[str],
    *,
    target: Path | None = None,
    find_links: str | list[str] | None = None,
    no_deps: bool = False,
    index_url: str | None = None,
    progress: Progress = None,
    cancel: threading.Event | None = None,
    log: Log = None,
    progress_span: tuple[float, float] | None = None,
    estimate_bytes: int = 0,
    phase: str = "python",
    label: str = "",
) -> None:
    target = target or PYTHON_DIR
    target.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--target",
        str(target),
        "--upgrade",
        "--only-binary",
        ":all:",
        "--no-input",
        "--disable-pip-version-check",
        "--progress-bar",
        "off",
        # A 2.1 GB wheel over a flaky link: retry instead of starting over.
        "--timeout",
        "30",
        "--retries",
        "10",
    ]
    links = [find_links] if isinstance(find_links, str) else list(find_links or [])
    for link in links:
        cmd += ["--find-links", link]
    if no_deps:
        cmd.append("--no-deps")
    cmd += packages
    env = os.environ.copy()
    env["PIP_INDEX_URL"] = index_url or os.environ.get(
        "XBASS_PIP_INDEX", DEFAULT_PIP_INDEX
    )
    env.setdefault("PIP_CACHE_DIR", str(HOME / "cache" / "pip"))
    env.setdefault("PIP_NO_INPUT", "1")
    env.setdefault("PIP_DISABLE_PIP_VERSION_CHECK", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    # Keep pip's download scratch dir inside XBASS_HOME: it is the only place
    # that grows in real time, so the progress watcher can read it.
    shutil.rmtree(PIP_TMP, ignore_errors=True)
    PIP_TMP.mkdir(parents=True, exist_ok=True)
    env["TMPDIR"] = env["TMP"] = env["TEMP"] = str(PIP_TMP)
    _log("$ " + " ".join(cmd), log)
    _log(f"  index: {env['PIP_INDEX_URL']}", log)
    _log(f"  tmp: {PIP_TMP}", log)
    stop = threading.Event()
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        env=env,
        **_no_window(),
    )
    assert proc.stdout is not None
    watch_state: dict[str, Any] = {}
    if progress and progress_span:
        base = _dir_bytes(target)
        threading.Thread(
            target=_watch_pip_bytes,
            args=(
                stop,
                target,
                PIP_TMP,
                base,
                int(estimate_bytes or 0),
                progress_span,
                phase,
                label,
                progress,
                log,
                watch_state,
            ),
            daemon=True,
        ).start()
    if cancel:
        def _watch_cancel() -> None:
            while proc.poll() is None:
                if cancel.is_set():
                    proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    return
                time.sleep(0.5)

        threading.Thread(target=_watch_cancel, daemon=True).start()
    tail: list[str] = []
    for line in proc.stdout:
        if cancel and cancel.is_set():
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
            stop.set()
            shutil.rmtree(PIP_TMP, ignore_errors=True)
            raise RuntimeError("安装已取消")
        text = line.rstrip()
        if text:
            _log(text, log)
            tail.append(text)
            del tail[:-25]
            # Do not let pip's resolver chatter overwrite the live byte counter
            # the watcher just published; only use it when nothing moved.
            if progress and time.monotonic() - watch_state.get("bytes_at", 0.0) > 3.0:
                progress(detail=text[-240:])
    stop.set()
    shutil.rmtree(PIP_TMP, ignore_errors=True)
    if cancel and cancel.is_set():
        raise RuntimeError("安装已取消")
    code = proc.wait()
    if code != 0:
        detail = "\n".join(tail[-25:])
        hint = ""
        if any(
            word in detail
            for word in ("ConnectionError", "Timeout", "timed out", "SSL", "ProxyError")
        ):
            hint = "\n（网络连接失败，请检查代理/VPN 或设置 XBASS_PIP_INDEX 后重试）"
        raise RuntimeError(f"pip 安装失败（退出码 {code}）{hint}\n{detail}")


def _pip_indexes() -> list[str]:
    primary = (os.environ.get("XBASS_PIP_INDEX") or "").strip() or DEFAULT_PIP_INDEX
    indexes = [primary]
    for fallback in PIP_INDEXES:
        if fallback not in indexes:
            indexes.append(fallback)
    return indexes


def _pip_shortlist(*, links: bool) -> list[str]:
    """Domestic mirrors first, official PyPI only as the very last attempt.

    ``links`` marks the CUDA build, which already fans out over two wheel
    indexes; mixing pypi.org in there would multiply the worst-case retry time
    without ever being the faster source in China.
    """
    indexes = [index for index in _pip_indexes() if index != FALLBACK_PIP_INDEX]
    shortlist = indexes[:4]
    if not links:
        shortlist = shortlist + [FALLBACK_PIP_INDEX]
    return shortlist


def _verify_python(progress: Progress = None, log: Log = None) -> dict[str, Any]:
    code = (
        "import json, torch, torchaudio, demucs, beat_this, soundfile, soxr, lameenc, "
        "pretty_midi, numpy, scipy, huggingface_hub, safetensors; "
        "info = {'torch': torch.__version__, 'cuda': bool(torch.cuda.is_available()), "
        "'devices': [torch.cuda.get_device_name(i) for i in range(torch.cuda.device_count())]}; "
        "print('" + VERIFY_TOKEN + " ' + json.dumps(info))"
    )
    env = os.environ.copy()
    env.update(env_additions())
    env.setdefault("PYTHONIOENCODING", "utf-8")
    _log("$ " + sys.executable + " -c <component import check>", log)
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=600,
        env=env,
        **_no_window(),
    )
    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "")[-2000:]
        raise RuntimeError("推理组件导入失败：\n" + tail)
    info: dict[str, Any] = {}
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if line.startswith(VERIFY_TOKEN):
            try:
                parsed = json.loads(line[len(VERIFY_TOKEN) :].strip())
            except ValueError:
                parsed = {}
            if isinstance(parsed, dict):
                info = parsed
    _log(
        f"component import check passed: torch={info.get('torch')} "
        f"cuda={info.get('cuda')}",
        log,
    )
    if info.get("devices"):
        _log("cuda devices: " + ", ".join(str(d) for d in info["devices"]), log)
    return info


def env_additions() -> dict[str, str]:
    return env()


def _install_python(
    profile: str, progress: Progress, cancel: threading.Event, log: Log
) -> dict[str, Any]:
    target = target_key()
    key = "mac-arm64" if target == "mac-arm64" else f"win-x64:{profile}"
    spec = TORCH_TARGETS.get(key)
    if not spec:
        raise RuntimeError(f"当前平台不支持组件安装：{target} / {profile}")
    # One pip run for torch *and* the audio/transcription stack.  Two runs with
    # ``--target`` would re-resolve everything (pip forces ignore_installed for
    # --target) and the second run would replace the CUDA wheel with the plain
    # CPU build from the package index.
    packages = list(spec["packages"]) + list(PACKAGES_COMMON)
    links = list(spec.get("find_links") or [])
    # torch + the audio/transcription stack; the extra slice keeps the rough
    # progress estimate from maxing out before pip finishes.
    estimate = int(PROFILE_INFO.get(profile, {}).get("pythonBytes") or 0) + 60_000_000
    if progress:
        progress(
            phase="python",
            progress=8,
            detail=f"安装 PyTorch 与音频依赖（{profile}）",
            bytes=0,
            totalBytes=0,
            speed=0,
        )
    # Mirror x index cartesian product, capped so a dead pair cannot burn the
    # whole first-run budget: CUDA has two wheel indexes, plain PyPI one.
    attempts = [
        (index, link)
        for link in (links or [None])
        for index in _pip_shortlist(links=bool(links))
    ]
    last_error: Exception | None = None
    for attempt, (index, link) in enumerate(attempts, start=1):
        try:
            _pip_install(
                packages,
                find_links=link,
                index_url=index,
                progress=progress,
                cancel=cancel,
                log=log,
                progress_span=(8.0, 46.0),
                estimate_bytes=estimate,
                phase="python",
                label="下载 PyTorch 与音频依赖",
            )
            last_error = None
            break
        except RuntimeError as exc:
            if cancel.is_set():
                raise
            last_error = exc
            _log(
                f"pip 源不可用（第 {attempt}/{len(attempts)} 次）："
                f"{index} / {link or '默认索引'}\n{exc}",
                log,
            )
            if progress:
                progress(
                    phase="python",
                    progress=8,
                    detail=f"下载失败，切换下载源重试（{attempt}/{len(attempts)}）",
                    bytes=0,
                    totalBytes=0,
                    speed=0,
                )
    if last_error is not None:
        raise last_error
    if progress:
        progress(
            phase="python",
            progress=48,
            detail="校验 Python 组件",
            bytes=0,
            totalBytes=0,
            speed=0,
        )
    info = _verify_python(progress=progress, log=log)
    marker: dict[str, Any] = {
        "installedAt": int(time.time()),
        "profile": profile,
        **{key: info.get(key) for key in ("torch", "cuda", "devices")},
    }
    PYTHON_DIR.mkdir(parents=True, exist_ok=True)
    PYTHON_MARKER.write_text(
        json.dumps(marker, ensure_ascii=False) + "\n", "utf-8"
    )
    return info


def _install_models(progress: Progress, cancel: threading.Event, log: Log) -> None:
    """Download the model snapshots one file at a time.

    Progress is reported per file (bytes of *this* download, its own speed and
    its own slice of the 48–88 bar) instead of a running total across the whole
    280MB set: the user then sees a component finish before the next one starts.
    """
    endpoint = (os.environ.get("HF_ENDPOINT") or "https://hf-mirror.com").strip().rstrip("/")
    files = [(repo, item) for repo in MODEL_REPOS for item in repo["files"]]
    total = sum(item["size"] for _repo, item in files) or 1
    base = 0
    for repo, file in files:
        snap = MODELS / "hub" / repo["name"] / "snapshots" / repo["revision"]
        snap.mkdir(parents=True, exist_ok=True)
        dest = snap / file["path"]
        current = dest.stat().st_size if dest.is_file() else 0
        lo = 48 + 40 * base / total
        base += file["size"]
        hi = 48 + 40 * base / total
        if current == file["size"]:
            continue
        url = (
            f"{endpoint}/{urllib.parse.quote(repo['repo'])}/resolve/"
            f"{repo['revision']}/{urllib.parse.quote(file['path'])}"
        )
        label = f"{repo['repo']}/{file['path']}"
        if progress:
            progress(
                phase="models",
                progress=round(lo, 1),
                detail=f"下载模型 {label}",
                bytes=0,
                totalBytes=file["size"],
                speed=0,
            )

        def report(*, _lo=lo, _hi=hi, _size=file["size"], **kw: Any) -> None:
            if not progress:
                return
            done = min(_size, int(kw.get("bytes") or 0))
            frac = done / _size if _size else 0.0
            progress(
                phase="models",
                progress=round(_lo + (_hi - _lo) * frac, 1),
                detail=kw.get("detail") or "",
                bytes=done,
                totalBytes=_size,
                speed=kw.get("speed") or 0,
            )

        _download(
            url,
            dest,
            size=file["size"],
            sha256=file["sha256"],
            label=label,
            progress=report if progress else None,
            cancel=cancel,
        )
    for repo in MODEL_REPOS:
        (MODELS / "hub" / repo["name"] / "refs").mkdir(parents=True, exist_ok=True)
        _write_ref(repo, MODELS)
    (MODELS / "CACHEDIR.TAG").write_text(
        "Signature: 8a477f597d28d172789f06886806bc55\n"
        "# This file is a cache directory tag created by XBass.\n",
        "utf-8",
    )


def _extract_member(archive: Path, member: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as zf:
            with zf.open(member) as src, dest.open("wb") as out:
                shutil.copyfileobj(src, out)
    else:
        with tarfile.open(archive) as tf:
            found = tf.extractfile(member)
            if found is None:
                raise RuntimeError(f"{archive.name}: 缺少 {member}")
            with found as src, dest.open("wb") as out:
                shutil.copyfileobj(src, out)
    dest.chmod(0o755)


def _install_node(progress: Progress, cancel: threading.Event, log: Log) -> None:
    spec = NODE_SPECS.get(target_key())
    if not spec:
        raise RuntimeError(f"没有 Node 组件：{target_key()}")
    dest = BIN_DIR / spec["exe"]
    archive = CACHE / spec["name"]
    if not dest.is_file():
        if progress:
            progress(
                phase="tools",
                progress=90,
                detail="下载 GP 导出组件 (Node)",
                bytes=0,
                totalBytes=spec["size"],
                speed=0,
            )

        def report(*, _size=spec["size"], **kw: Any) -> None:
            if not progress:
                return
            done = min(_size, int(kw.get("bytes") or 0))
            progress(
                phase="tools",
                progress=round(90 + 2.5 * (done / _size if _size else 0), 1),
                detail=kw.get("detail") or "",
                bytes=done,
                totalBytes=_size,
                speed=kw.get("speed") or 0,
            )

        _download(
            spec["url"],
            archive,
            size=spec["size"],
            sha256=spec["sha256"],
            label=spec["name"],
            progress=report if progress else None,
            cancel=cancel,
        )
        _extract_member(archive, spec["member"], dest)
        _log(f"node -> {dest}", log)
    else:
        _log(f"node already present: {dest}", log)


def _install_ffmpeg(progress: Progress, cancel: threading.Event, log: Log) -> None:
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    dest = BIN_DIR / exe
    if dest.is_file():
        _log(f"ffmpeg already present: {dest}", log)
        return
    if progress:
        progress(
            phase="tools",
            progress=93,
            detail="下载音频解码器 (ffmpeg)",
            bytes=0,
            totalBytes=40_000_000,
            speed=0,
        )
    tmp = CACHE / "ffmpeg-pkg"
    last_error: Exception | None = None
    for index in _pip_indexes():
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            _pip_install(
                [FFMPEG_PACKAGE],
                target=tmp,
                no_deps=True,
                index_url=index,
                progress=progress,
                cancel=cancel,
                log=log,
                progress_span=(93.0, 96.0),
                estimate_bytes=40_000_000,
                phase="tools",
                label="下载音频解码器 (ffmpeg)",
            )
            last_error = None
            break
        except RuntimeError as exc:
            if cancel.is_set():
                raise
            last_error = exc
            _log(f"pip 源不可用（ffmpeg）：{index}\n{exc}", log)
    if last_error is not None:
        raise last_error
    binaries = sorted((tmp / "imageio_ffmpeg" / "binaries").glob("ffmpeg-*"))
    wanted = [p for p in binaries if p.suffix == ".exe"] if os.name == "nt" else [
        p for p in binaries if p.suffix != ".exe"
    ]
    if not wanted:
        raise RuntimeError("ffmpeg wheel 中没有可执行文件")
    shutil.copy2(wanted[0], dest)
    dest.chmod(0o755)
    shutil.rmtree(tmp, ignore_errors=True)
    _log(f"ffmpeg -> {dest}", log)


def _check_disk(profile: str) -> None:
    info = PROFILE_INFO.get(profile, PROFILE_INFO["cpu"])
    free = _free_bytes()
    if free and free < info["requiredBytes"]:
        need = info["requiredBytes"] // (1024**2)
        have = free // (1024**2)
        raise RuntimeError(f"磁盘空间不足：需要约 {need} MB，当前可用 {have} MB")


def install(
    profile: str | None = None,
    *,
    progress: Progress = None,
    cancel: threading.Event | None = None,
    log: Log = None,
) -> dict[str, Any]:
    if not packaged_mode():
        raise RuntimeError("开发模式不需要安装组件")
    chosen = profile or detect_profile()
    if chosen not in PROFILE_INFO:
        chosen = detect_profile()
    if chosen == "cuda" and not nvidia_ready():
        _log("未检测到可用的 NVIDIA 显卡，安装方案回退到 CPU 兼容模式", log)
        chosen = "cpu"
    cancel = cancel or threading.Event()
    PYTHON_DIR.mkdir(parents=True, exist_ok=True)
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    MODELS.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    (HOME / "logs").mkdir(parents=True, exist_ok=True)

    if progress:
        progress(phase="check", progress=1, detail="检查磁盘空间")
    _check_disk(chosen)
    # Persist the profile before the long download starts: ``status()`` polls
    # this file, and probing ``nvidia-smi`` on every poll flashed a console
    # window on Windows.
    state = _state()
    state.update({"profile": chosen, "startedAt": int(time.time())})
    _write_state(state)
    _log(f"profile: {chosen}（requested: {profile or 'auto'}）", log)
    gpu = gpu_info()
    if gpu["detected"]:
        _log("nvidia: " + "; ".join(gpu["names"]), log)
    else:
        _log("nvidia: 未检测到可用的 NVIDIA 显卡", log)

    info: dict[str, Any] = {}
    if not python_component_ready():
        info = _install_python(chosen, progress, cancel, log)
    else:
        _log("python components already present", log)
        info = {key: state.get(key) for key in ("torch", "cuda", "devices")}
        if progress:
            progress(
                phase="python",
                progress=48,
                detail="Python 组件已安装",
                bytes=0,
                totalBytes=0,
                speed=0,
            )
    if chosen == "cuda" and info.get("cuda") is False:
        # torch CUDA wheel installed but no usable device: keep the CPU runtime,
        # just stop claiming this is a CUDA install.
        _log(
            "已安装 CUDA 版 torch，但 torch.cuda.is_available() 为 False；按 CPU 兼容模式运行",
            log,
        )
        if progress:
            progress(
                phase="python",
                progress=48,
                detail="CUDA 不可用，已切换为 CPU 兼容模式",
                bytes=0,
                totalBytes=0,
                speed=0,
            )
        chosen = "cpu"
    if not model_ready():
        _install_models(progress, cancel, log)
    else:
        _log("models already present", log)
        if progress:
            progress(
                phase="models",
                progress=88,
                detail="模型已就绪",
                bytes=0,
                totalBytes=0,
                speed=0,
            )
    if not node_ready():
        _install_node(progress, cancel, log)
    if not ffmpeg_ready():
        _install_ffmpeg(progress, cancel, log)

    if progress:
        progress(
            phase="verify",
            progress=98,
            detail="校验安装结果",
            bytes=0,
            totalBytes=0,
            speed=0,
        )
    if not ready():
        missing = [
            component["label"]
            for component in _component_status()
            if not component["ready"]
        ]
        raise RuntimeError("组件校验失败：" + "、".join(missing))
    _write_state(
        {
            "profile": chosen,
            "requestedProfile": profile or detect_profile(),
            "installedAt": int(time.time()),
            "version": 2,
            "node": NODE_VERSION,
            "ffmpeg": FFMPEG_PACKAGE,
            **{key: info.get(key) for key in ("torch", "cuda", "devices")},
        }
    )
    if progress:
        progress(
            phase="ready",
            progress=100,
            detail="组件准备完成",
            bytes=0,
            totalBytes=0,
            speed=0,
        )
    return status(chosen)


def reset() -> None:
    """Remove downloaded components (models/runtime/tools), keeping user data."""
    for path in (PYTHON_DIR, BIN_DIR, MODELS, HOME / "cache"):
        shutil.rmtree(path, ignore_errors=True)
    STATE_FILE.unlink(missing_ok=True)


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status", action="store_true", help="print component status")
    parser.add_argument("--install", action="store_true", help="install components")
    parser.add_argument("--profile", choices=sorted(PROFILE_INFO), default=None)
    parser.add_argument("--reset", action="store_true", help="remove downloaded components")
    args = parser.parse_args()
    if args.reset:
        reset()
        return 0
    if args.install:
        install(args.profile, log=lambda line: print(line, flush=True))
        return 0
    print(json.dumps(status(args.profile), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
