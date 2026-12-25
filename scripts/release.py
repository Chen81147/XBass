#!/usr/bin/env python3
"""Build portable XBass distributions (zip / dmg / exe).

Two payload variants share the same layout::

    XBass/
      runtime/            bundled CPython (+ all packages in offline builds)
      bin/                node + ffmpeg              (offline only)
      models/huggingface/ offline model cache        (offline only)
      app/backend/        FastAPI app
      app/web/dist/       built frontend
      scripts/            workers, component installer + launcher

``slim`` (default) ships only the Python runtime, the core backend deps and
the web UI.  Torch, Demucs, Dettato weights, Node and ffmpeg are downloaded
into ``XBASS_HOME`` on first launch by ``scripts/components.py``.  ``offline``
keeps everything bundled for no-network installs.

Examples (run with the pipeline venv):

    .venv/bin/python scripts/release.py --target mac-arm64 --formats zip,dmg
    .venv/bin/python scripts/release.py --target win-x64 --formats zip
    .venv/bin/python scripts/release.py --variant offline --formats zip

Windows packages are cross-built on macOS from Windows wheels; they still need
a real Windows machine for end-to-end testing. No code signing is performed.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".cache" / "release"
OUT = ROOT / "dist-release"
WORK = OUT / ".work"

PBS_TAG = "20261201"
PBS_PY = "3.11.18"
NODE_VERSION = "22.23.5"
IMAGEIO_FFMPEG = "0.8.2"
# GitHub release assets are extremely slow from some networks. Both mirrors
# carry the same python-build-standalone builds; override with env vars when
# building elsewhere.
PBS_MIRROR = os.environ.get(
    "XBASS_PBS_MIRROR",
    "https://mirror.nju.edu.cn/github-release/astral-sh/python-build-standalone",
)
NODE_MIRROR = os.environ.get("XBASS_NODE_MIRROR", "https://npmmirror.com/mirrors/node")
TORCH_MAC = "2.15.0"
TORCHAUDIO_MAC = "2.11.1"
# One Windows package: CUDA wheels that fall back to CPU when no usable GPU or
# driver is present. torchaudio has no cu132 build, but Beat This! only uses it
# for CPU-side spectrograms, so the PyPI wheel is enough.
TORCH_WIN = "2.15.0+cu132"
TORCHAUDIO_WIN = "2.11.0"
# Aliyun mirrors the PyTorch wheel index; the official download.pytorch.org
# host is ~300KB/s from this network.
TORCH_WIN_INDEX = os.environ.get(
    "XBASS_TORCH_MIRROR", "https://mirrors.aliyun.com/pytorch-wheels/cu132"
)
PYPI_MIRROR = "https://mirrors.aliyun.com/pypi/simple"

# Core backend packages.  Both variants need these; slim stops here and lets
# the first-run installer add torch/demucs/beat-this/audio libs.
CORE_PACKAGES = [
    "fastapi==0.165.0",
    "uvicorn[standard]==0.55.0",
    "python-multipart==0.0.34",
    "mido==1.3.3",
    "psutil==7.2.2",
]

# Pinned top-level packages. Windows and macOS resolve the same versions; only
# torch/torchaudio differ because of the CUDA wheel index.
COMMON_PACKAGES = CORE_PACKAGES + [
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

SCRIPTS = [
    "launch_app.py",
    "components.py",
    "xbass_logging.py",
    "device_utils.py",
    "detect_device.py",
    "detect_tempo.py",
    "dettato_worker.py",
    "separate_worker.py",
    "midi_to_alphatex.py",
]

PBS_ASSETS = {
    "mac-arm64": (
        f"cpython-{PBS_PY}+{PBS_TAG}-aarch64-apple-darwin-install_only_stripped.tar.gz"
    ),
    "win-x64": (
        f"cpython-{PBS_PY}+{PBS_TAG}-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
    ),
}

PLATFORM_TAGS = {
    "mac-arm64": "aarch64-apple-darwin",
    "win-x64": "x86_64-pc-windows-msvc",
}

NODE_ASSETS = {
    "mac-arm64": f"node-v{NODE_VERSION}-darwin-arm64.tar.gz",
    "win-x64": f"node-v{NODE_VERSION}-win-x64.zip",
}


def log(message: str) -> None:
    print(f"==> {message}", flush=True)


def _resolve(part: str) -> str:
    """Resolve an executable name the way a shell would.

    Windows has no execvpe: ``CreateProcess`` does not apply ``PATHEXT``, and
    ``npm``/``npx`` only exist as ``.cmd`` shims (plus an unusable extensionless
    shell script), so a bare ``"npm"`` raises WinError 2.
    """
    if os.name == "nt":
        for ext in (".exe", ".cmd", ".bat"):
            found = shutil.which(part + ext)
            if found:
                return found
    return shutil.which(part) or part


def run(cmd: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    argv = [str(part) for part in cmd]
    argv[0] = _resolve(argv[0])
    log(" ".join(argv))
    subprocess.run(argv, cwd=cwd, env=env, check=True)


def version() -> str:
    data = json.loads((ROOT / "app" / "web" / "package.json").read_text("utf-8"))
    return str(data.get("version") or "0.0.0")


def download(url: str, dest: Path) -> Path:
    if dest.is_file() and dest.stat().st_size > 0:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    log(f"download {url}")
    with urllib.request.urlopen(url, timeout=120) as response, part.open("wb") as fh:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        while chunk := response.read(1024 * 1024):
            fh.write(chunk)
            done += len(chunk)
            if total:
                pct = done * 100 // total
                print(f"\r    {done // (1024 * 1024)} / {total // (1024 * 1024)} MB ({pct}%)", end="", flush=True)
    print()
    part.replace(dest)
    return dest


def _safe_extract_tar(archive: Path, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as tar:
        tar.extractall(dest, filter="data")
    return dest


def _safe_extract_zip(archive: Path, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as zf:
        zf.extractall(dest)
    return dest


def prepare_runtime(payload: Path, target: str) -> Path:
    archive = download(
        f"{PBS_MIRROR}/{PBS_TAG}/{urllib.request.quote(PBS_ASSETS[target])}",
        CACHE / "python" / PBS_ASSETS[target],
    )
    tmp = WORK / target / "python"
    shutil.rmtree(tmp, ignore_errors=True)
    _safe_extract_tar(archive, tmp)
    source = tmp / "python"
    runtime = payload / "runtime"
    shutil.move(str(source), str(runtime))
    shutil.rmtree(tmp, ignore_errors=True)
    return runtime


def site_packages(runtime: Path, target: str) -> Path:
    if target == "win-x64":
        return runtime / "Lib" / "site-packages"
    return runtime / "lib" / f"python{PBS_PY.rsplit('.', 1)[0]}" / "site-packages"


def uv_install(
    destination: Path,
    target: str,
    packages: list[str],
    *,
    find_links: str | None = None,
    no_deps: bool = False,
) -> None:
    env = os.environ.copy()
    env.setdefault("UV_DEFAULT_INDEX", PYPI_MIRROR)
    if target == "mac-arm64":
        env.setdefault("MACOSX_DEPLOYMENT_TARGET", "14.0")
    cmd = [
        "uv",
        "pip",
        "install",
        "--target",
        str(destination),
        "--python-platform",
        PLATFORM_TAGS[target],
        "--python-version",
        PBS_PY.rsplit(".", 1)[0],
        "--only-binary",
        ":all:",
        "--no-cache",
        "--no-progress",
    ]
    if no_deps:
        cmd.append("--no-deps")
    if find_links:
        cmd += ["--find-links", find_links]
    cmd += packages
    run(cmd, env=env)


def prepare_python_packages(payload: Path, target: str, variant: str = "slim") -> None:
    runtime = payload / "runtime"
    site = site_packages(runtime, target)
    site.mkdir(parents=True, exist_ok=True)
    packages = list(COMMON_PACKAGES) if variant == "offline" else list(CORE_PACKAGES)
    if variant == "offline":
        if target == "mac-arm64":
            packages += [f"torch=={TORCH_MAC}", f"torchaudio=={TORCHAUDIO_MAC}"]
            uv_install(site, target, packages)
        else:
            packages += [f"torch=={TORCH_WIN}", f"torchaudio=={TORCHAUDIO_WIN}"]
            uv_install(site, target, packages, find_links=TORCH_WIN_INDEX)
    else:
        uv_install(site, target, packages)

    # Dettato is vendored source; copying the package avoids building a wheel
    # and keeps the release script independent of build backends.  Slim builds
    # ship the source too: the runtime torch it needs arrives on first launch.
    source = ROOT / "vendor" / "dettato" / "src" / "dettato"
    dest = site / "dettato"
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(
        source,
        dest,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )


def prepare_node(payload: Path, target: str) -> None:
    asset = NODE_ASSETS[target]
    archive = download(
        f"{NODE_MIRROR}/v{NODE_VERSION}/{asset}",
        CACHE / "node" / asset,
    )
    tmp = WORK / target / "node"
    shutil.rmtree(tmp, ignore_errors=True)
    if asset.endswith(".zip"):
        _safe_extract_zip(archive, tmp)
        source = tmp / f"node-v{NODE_VERSION}-win-x64" / "node.exe"
    else:
        _safe_extract_tar(archive, tmp)
        source = tmp / f"node-v{NODE_VERSION}-darwin-arm64" / "bin" / "node"
    bin_dir = payload / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, bin_dir / source.name)
    (bin_dir / source.name).chmod(0o755)
    shutil.rmtree(tmp, ignore_errors=True)


def prepare_ffmpeg(payload: Path, target: str) -> None:
    tmp = WORK / target / "ffmpeg"
    shutil.rmtree(tmp, ignore_errors=True)
    uv_install(tmp, target, [f"imageio-ffmpeg=={IMAGEIO_FFMPEG}"], no_deps=True)
    binaries = tmp / "imageio_ffmpeg" / "binaries"
    candidates = sorted(binaries.glob("ffmpeg-*"))
    wanted = [p for p in candidates if p.suffix == ".exe"] if target == "win-x64" else [
        p for p in candidates if p.suffix != ".exe"
    ]
    if not wanted:
        raise SystemExit(f"no ffmpeg binary in {binaries}")
    name = "ffmpeg.exe" if target == "win-x64" else "ffmpeg"
    shutil.copy2(wanted[0], payload / "bin" / name)
    (payload / "bin" / name).chmod(0o755)
    shutil.rmtree(tmp, ignore_errors=True)


def prepare_models(payload: Path) -> None:
    source = ROOT / ".cache" / "huggingface"
    if not (source / "hub").is_dir():
        run([sys.executable, str(ROOT / "scripts" / "fetch_models.py"), "--out", str(source)])
    sys.path.insert(0, str(ROOT / "scripts"))
    from fetch_models import materialize  # noqa: PLC0415

    dest = payload / "models" / "huggingface"
    shutil.rmtree(dest, ignore_errors=True)
    count = materialize(source, dest)
    log(f"models: {count} snapshot(s), {dir_size(dest) // (1024 * 1024)} MB")


def prepare_frontend(payload: Path, build_version: str, variant: str = "slim") -> None:
    web_root = ROOT / "app" / "web"
    build_env = os.environ.copy()
    build_env["XBASS_BUILD_VERSION"] = build_version
    run(["npm", "run", "build"], cwd=web_root, env=build_env)
    # The browser bundle and the headless GP7 exporter both stamp the version
    # into exported scores/PDFs.  Keep them on the same build version even when
    # --version overrides package.json.
    pkg_data = json.loads((web_root / "package.json").read_text("utf-8"))
    pkg_data["version"] = build_version
    web_dest = payload / "app" / "web"
    web_dest.mkdir(parents=True, exist_ok=True)
    (web_dest / "package.json").write_text(
        json.dumps(pkg_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    dist = web_root / "dist"
    if not (dist / "index.html").is_file():
        raise SystemExit("frontend build did not produce dist/index.html")
    shutil.copytree(dist, payload / "app" / "web" / "dist", dirs_exist_ok=True)
    alpha = ROOT / "app" / "web" / "node_modules" / "@coderline" / "alphatab"
    if not alpha.is_dir():
        raise SystemExit("node_modules/@coderline/alphatab is missing; run npm install")
    alpha_dest = payload / "app" / "web" / "node_modules" / "@coderline" / "alphatab"
    if variant == "offline":
        shutil.copytree(alpha, alpha_dest, dirs_exist_ok=True)
    else:
        # The headless exporter only needs the ESM entry points.  Skipping the
        # fonts/soundfont and CommonJS builds saves ~11MB in the slim payload.
        alpha_dest.mkdir(parents=True, exist_ok=True)
        (alpha_dest / "dist").mkdir(parents=True, exist_ok=True)
        for name in ("package.json", "LICENSE"):
            source = alpha / name
            if source.is_file():
                shutil.copy2(source, alpha_dest / name)
        for name in ("alphaTab.mjs", "alphaTab.core.mjs"):
            source = alpha / "dist" / name
            if not source.is_file():
                raise SystemExit(f"alphaTab asset missing: {source}")
            shutil.copy2(source, alpha_dest / "dist" / name)
    # The headless exporter reads fflate from node_modules; slim otherwise only
    # carries alphaTab, so copy the tiny package explicitly.
    fflate = web_root / "node_modules" / "fflate"
    if not (fflate / "package.json").is_file():
        raise SystemExit("node_modules/fflate is missing; run npm install")
    shutil.copytree(fflate, web_dest / "node_modules" / "fflate", dirs_exist_ok=True)
    web_scripts = web_dest / "scripts"
    web_scripts.mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        web_root / "scripts" / "alphatex-to-gp7.mjs",
        web_scripts / "alphatex-to-gp7.mjs",
    )


def assemble_payload(target: str, build_version: str, variant: str = "slim") -> Path:
    payload = WORK / target / "XBass"
    shutil.rmtree(payload, ignore_errors=True)
    payload.mkdir(parents=True)

    prepare_frontend(payload, build_version, variant)
    prepare_runtime(payload, target)
    prepare_python_packages(payload, target, variant)
    if variant == "offline":
        prepare_node(payload, target)
        prepare_ffmpeg(payload, target)
        prepare_models(payload)

    backend = payload / "app" / "backend"
    backend.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "app" / "backend" / "main.py", backend / "main.py")

    scripts = payload / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    for name in SCRIPTS:
        shutil.copy2(ROOT / "scripts" / name, scripts / name)

    (payload / "VERSION").write_text(build_version + "\n", encoding="utf-8")
    return payload


def dir_size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


# --------------------------------------------------------------------------- mac app


INFO_PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>XBass</string>
  <key>CFBundleDisplayName</key><string>XBass</string>
  <key>CFBundleIdentifier</key><string>com.xbass.desktop</string>
  <key>CFBundleVersion</key><string>{version}</string>
  <key>CFBundleShortVersionString</key><string>{version}</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>XBass</string>
  <key>CFBundleIconFile</key><string>XBass</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>LSUIElement</key><true/>
</dict>
</plist>
"""

MAC_LAUNCHER = """#!/bin/sh
set -eu
RES="$(cd "$(dirname "$0")/../Resources" && pwd)"
export XBASS_HOME="${XBASS_HOME:-$HOME/Library/Application Support/XBass}"
export PATH="$RES/bin:$PATH"
export PYTHONUTF8=1
exec "$RES/runtime/bin/python3" "$RES/scripts/launch_app.py" "$@"
"""

ICON_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><style>
html,body{margin:0;width:1024px;height:1024px;background:transparent}
body{display:flex;align-items:center;justify-content:center}
</style></head><body>
<svg xmlns="http://www.w3.org/2000/svg" width="824" height="824" viewBox="0 0 1024 1024">
  <defs>
    <clipPath id="clip"><rect width="1024" height="1024" rx="224"/></clipPath>
    <linearGradient id="base" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#74C9FF"/>
      <stop offset="0.45" stop-color="#44A2FF"/>
      <stop offset="1" stop-color="#2A72E8"/>
    </linearGradient>
    <filter id="blur90" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="90"/></filter>
    <filter id="blur40" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="40"/></filter>
    <filter id="blur22" x="-40%" y="-40%" width="180%" height="180%"><feGaussianBlur stdDeviation="22"/></filter>
    <filter id="blur14" x="-40%" y="-40%" width="180%" height="180%"><feGaussianBlur stdDeviation="14"/></filter>
    <filter id="blur6" x="-30%" y="-30%" width="160%" height="160%"><feGaussianBlur stdDeviation="6"/></filter>
    <radialGradient id="vignette" cx="0.5" cy="0.42" r="0.75">
      <stop offset="0.58" stop-color="#0E3F9E" stop-opacity="0"/>
      <stop offset="1" stop-color="#0E3F9E" stop-opacity="0.30"/>
    </radialGradient>
    <linearGradient id="xglass" gradientUnits="userSpaceOnUse" x1="110" y1="120" x2="900" y2="900">
      <stop offset="0" stop-color="#DBEEFF" stop-opacity="0.72"/>
      <stop offset="0.15" stop-color="#B4DCFF" stop-opacity="0.64"/>
      <stop offset="0.30" stop-color="#8BC6FF" stop-opacity="0.58"/>
      <stop offset="0.39" stop-color="#FFFFFF" stop-opacity="0.86"/>
      <stop offset="0.45" stop-color="#8BC4FF" stop-opacity="0.62"/>
      <stop offset="0.65" stop-color="#6FAFFF" stop-opacity="0.66"/>
      <stop offset="0.82" stop-color="#F0F8FF" stop-opacity="0.84"/>
      <stop offset="0.92" stop-color="#9ECBFF" stop-opacity="0.64"/>
      <stop offset="1" stop-color="#6AA4F0" stop-opacity="0.68"/>
    </linearGradient>
    <linearGradient id="textglass" gradientUnits="userSpaceOnUse" x1="0" y1="292" x2="0" y2="606">
      <stop offset="0" stop-color="#FFFFFF"/>
      <stop offset="0.35" stop-color="#F6FBFF"/>
      <stop offset="0.72" stop-color="#FFFFFF"/>
      <stop offset="0.90" stop-color="#D9EAFF"/>
      <stop offset="1" stop-color="#B9D4FA"/>
    </linearGradient>
    <linearGradient id="textsheen" gradientUnits="userSpaceOnUse" x1="0" y1="292" x2="0" y2="606">
      <stop offset="0" stop-color="#FFFFFF" stop-opacity="0.95"/>
      <stop offset="0.14" stop-color="#FFFFFF" stop-opacity="0.30"/>
      <stop offset="0.26" stop-color="#FFFFFF" stop-opacity="0"/>
    </linearGradient>
    <linearGradient id="streakgrad" gradientUnits="userSpaceOnUse" x1="0" y1="634" x2="0" y2="724">
      <stop offset="0" stop-color="#FFF0A6"/>
      <stop offset="0.25" stop-color="#FFD23F"/>
      <stop offset="0.62" stop-color="#FFB21C"/>
      <stop offset="1" stop-color="#F08A00"/>
    </linearGradient>
    <filter id="grain" x="0" y="0" width="100%" height="100%">
      <feTurbulence type="fractalNoise" baseFrequency="0.8" numOctaves="2" seed="7" stitchTiles="stitch"/>
      <feColorMatrix type="saturate" values="0"/>
    </filter>
  </defs>
  <g clip-path="url(#clip)">
    <rect width="1024" height="1024" fill="url(#base)"/>
    <g filter="url(#blur90)">
      <circle cx="230" cy="180" r="340" fill="#BDE7FF" opacity="0.62"/>
      <circle cx="760" cy="800" r="380" fill="#124FC4" opacity="0.38"/>
      <circle cx="820" cy="220" r="260" fill="#9BDDFF" opacity="0.34"/>
    </g>
    <rect width="1024" height="1024" fill="url(#vignette)"/>
    <g transform="translate(0 26)" filter="url(#blur22)" opacity="0.36">
      <g fill="none" stroke="#002B7A" stroke-width="108" stroke-linejoin="miter">
        <path d="M 157.6 162 H 283.6 L 740.4 862 H 866.4"/>
        <path d="M 989.6 162 H 863.6 L 160.4 862 H 34.4"/>
      </g>
    </g>
    <g fill="none" stroke="#7CC6FF" stroke-opacity="0.42" stroke-width="113" stroke-linejoin="miter" filter="url(#blur6)">
      <path d="M 157.6 162 H 283.6 L 740.4 862 H 866.4"/>
      <path d="M 989.6 162 H 863.6 L 160.4 862 H 34.4"/>
    </g>
    <g fill="none" stroke="#FFFFFF" stroke-opacity="0.86" stroke-width="108" stroke-linejoin="miter">
      <path d="M 157.6 162 H 283.6 L 740.4 862 H 866.4"/>
      <path d="M 989.6 162 H 863.6 L 160.4 862 H 34.4"/>
    </g>
    <g fill="none" stroke="url(#xglass)" stroke-width="88" stroke-linejoin="miter">
      <path d="M 157.6 162 H 283.6 L 740.4 862 H 866.4"/>
      <path d="M 989.6 162 H 863.6 L 160.4 862 H 34.4"/>
    </g>
    <g transform="translate(0 590) skewX(-10) translate(0 -590)">
      <text x="512" y="590" text-anchor="middle" font-family="'Helvetica Neue', Helvetica, Arial, sans-serif" font-size="338" font-weight="900" letter-spacing="-8" fill="#00327F" opacity="0.40" transform="translate(0 10)" filter="url(#blur14)">BASS</text>
      <text x="512" y="590" text-anchor="middle" font-family="'Helvetica Neue', Helvetica, Arial, sans-serif" font-size="338" font-weight="900" letter-spacing="-8" fill="url(#textglass)">BASS</text>
      <text x="512" y="590" text-anchor="middle" font-family="'Helvetica Neue', Helvetica, Arial, sans-serif" font-size="338" font-weight="900" letter-spacing="-8" fill="url(#textsheen)">BASS</text>
    </g>
    <g fill="none" stroke="#FFC21A" stroke-linecap="round" opacity="0.42" filter="url(#blur14)">
      <path d="M96 648 H 820" stroke-width="22"/>
      <path d="M250 700 H 948" stroke-width="14" opacity="0.8"/>
    </g>
    <g fill="none" stroke="url(#streakgrad)" stroke-linecap="round">
      <path d="M96 648 H 820" stroke-width="20" stroke-opacity="1.0"/>
      <path d="M250 700 H 948" stroke-width="12" stroke-opacity="0.88"/>
    </g>
    <g fill="none" stroke="#FFFBE6" stroke-linecap="round">
      <path d="M104 642 H 812" stroke-width="4" stroke-opacity="0.86"/>
      <path d="M256 695 H 940" stroke-width="2.4" stroke-opacity="0.66"/>
    </g>
    <rect width="1024" height="1024" filter="url(#grain)" opacity="0.05"/>
    <ellipse cx="205" cy="128" rx="140" ry="64" fill="#FFFFFF" opacity="0.32" filter="url(#blur40)"/>
  </g>
</svg></body></html>
"""


def make_icns(work: Path) -> Path:
    html = work / "icon.html"
    html.write_text(ICON_HTML, encoding="utf-8")
    png = work / "icon.png"
    chrome = Path(
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    )
    if chrome.is_file():
        run(
            [
                str(chrome),
                "--headless=new",
                "--disable-gpu",
                "--hide-scrollbars",
                "--default-background-color=00000000",
                f"--screenshot={png}",
                "--window-size=1024,1024",
                html.as_uri(),
            ]
        )
    else:
        raise SystemExit("Google Chrome is required to render the app icon")

    iconset = work / "XBass.iconset"
    shutil.rmtree(iconset, ignore_errors=True)
    iconset.mkdir()
    for size in (16, 32, 64, 128, 256, 512):
        for scale, suffix in ((1, ""), (2, "@2x")):
            out = iconset / f"icon_{size}x{size}{suffix}.png"
            run(
                [
                    "sips",
                    "-z",
                    str(size * scale),
                    str(size * scale),
                    str(png),
                    "--out",
                    str(out),
                ],
                env={**os.environ, "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
            )
    icns = work / "XBass.icns"
    run(["iconutil", "-c", "icns", str(iconset), "-o", str(icns)])
    return icns


def make_app(payload: Path, build_version: str) -> Path:
    app = WORK / "mac-arm64" / "XBass.app"
    shutil.rmtree(app, ignore_errors=True)
    contents = app / "Contents"
    macos = contents / "MacOS"
    macos.mkdir(parents=True)
    (contents / "Info.plist").write_text(
        INFO_PLIST.format(version=build_version), encoding="utf-8"
    )
    launcher = macos / "XBass"
    launcher.write_text(MAC_LAUNCHER, encoding="utf-8")
    launcher.chmod(0o755)
    icns = make_icns(WORK / "mac-arm64")
    # Move the payload itself to Contents/Resources so ``$RES/runtime`` etc.
    # resolve; moving it into an existing Resources directory would nest it.
    resources = contents / "Resources"
    if resources.exists():
        shutil.rmtree(resources)
    shutil.move(str(payload), str(resources))
    shutil.copy2(icns, resources / "XBass.icns")
    return app


def sign_app(app: Path) -> None:
    log("ad-hoc codesign (not notarized)")
    subprocess.run(
        ["codesign", "--force", "--deep", "--sign", "-", str(app)],
        check=True,
    )


# --------------------------------------------------------------------------- windows launcher


WIN_LAUNCHER = """@echo off
setlocal
set "ROOT=%~dp0"
if "%XBASS_HOME%"=="" set "XBASS_HOME=%LOCALAPPDATA%\\XBass"
set "PATH=%ROOT%bin;%PATH%"
set "PYTHONUTF8=1"
start "" "%ROOT%runtime\\pythonw.exe" "%ROOT%scripts\\launch_app.py"
"""

WIN_DEBUG = """@echo off
setlocal
set "ROOT=%~dp0"
if "%XBASS_HOME%"=="" set "XBASS_HOME=%LOCALAPPDATA%\\XBass"
set "PATH=%ROOT%bin;%PATH%"
set "PYTHONUTF8=1"
"%ROOT%runtime\\python.exe" "%ROOT%scripts\\launch_app.py"
pause
"""

# Windows cannot overwrite a running python.exe/pythonw.exe, so an in-place
# upgrade fails with "process already exists" unless the backend is stopped
# first.  This is the documented, one-double-click way to do that.
WIN_STOP = """@echo off
setlocal
set "ROOT=%~dp0"
if "%XBASS_HOME%"=="" set "XBASS_HOME=%LOCALAPPDATA%\\XBass"
set "PATH=%ROOT%bin;%PATH%"
set "PYTHONUTF8=1"
"%ROOT%runtime\\python.exe" "%ROOT%scripts\\launch_app.py" --stop --force
pause
"""

README_WIN = """XBass 使用说明
================

1. 解压整个文件夹到可写位置（桌面、文档都可以），不要放在 C:\\Program Files。
2. 双击 XBass.cmd 启动；浏览器会打开一个没有地址栏的 XBass 窗口。
3. 首次启动需要在网页里安装运行组件：
   · CPU 模式约下载 560MB，NVIDIA CUDA 模式约 2.4GB；
   · 检测到 NVIDIA 显卡时默认选中 CUDA，可手动切到 CPU；
   · 安装期间保持联网，完成后即可离线使用。
4. 如果 Windows 提示“已保护你的电脑”，点“更多信息 → 仍要运行”。
5. 作品和日志在 %LOCALAPPDATA%\\XBass，重新解压或升级不会删除。
6. 关闭窗口不会结束后台服务；需要彻底退出时双击 XBass-stop.cmd。
7. 升级：先双击 XBass-stop.cmd 停止后台服务，再把新版本解压覆盖到同一目录。
   正在运行的 python.exe 无法被覆盖，直接覆盖会报“进程已存在 / 文件被占用”。
   从 0.2.0 或更早版本升级时旧目录还没有 XBass-stop.cmd，
   请先在任务管理器结束 pythonw.exe / python.exe，再覆盖解压。

如果双击没有反应，运行 XBass-debug.cmd，把窗口里的错误发给我们。
"""

README_MAC = """XBass 使用说明
================

系统要求：仅支持苹果 M 系列芯片（Apple Silicon，arm64）的 Mac，不支持 Intel 芯片 Mac。
最低系统版本：macOS 14。

1. 把 XBass 拖进 Applications（或任意可写文件夹）。
2. 第一次打开：先右键 XBass → 打开 → 再点“打开”。
   如果系统没有给出“打开”选项（macOS 15 及以上），前往
   系统设置 → 隐私与安全性 → 安全性，在底部点击“仍要打开”。
   未签名应用直接双击会被 macOS 拦住，这是正常现象。
3. 浏览器会打开一个没有地址栏的 XBass 窗口。
4. 首次启动需要在网页里安装运行组件（约下载 550MB），
   安装期间保持联网，完成后即可离线使用。
5. 作品和日志在 ~/Library/Application Support/XBass，卸载不会删除。
6. 关闭窗口不会结束后台服务；需要彻底退出时运行：

   "/Applications/XBass.app/Contents/MacOS/XBass" --stop --force

   如果仍然提示服务在运行（例如手动启动过），用：

   lsof -ti tcp:8000-8004 | xargs kill 2>/dev/null

7. 升级：把新版本拖进 Applications 覆盖即可；新版首次打开会自动重启旧后台，
   让新代码生效。若启动台仍显示旧图标，打开首选项 → 关于，点击图标下方的
   刷新按钮；仍不生效时可注销后重新登录。
"""


# --------------------------------------------------------------------------- packaging


def verify_windows_payload(payload: Path, variant: str = "slim") -> None:
    """Sanity-check the cross-built Windows tree before zipping it.

    There is no Windows machine in the build environment, so this only catches
    layout/resolution mistakes (missing interpreter, DLLs, models, frontend).
    """
    site = site_packages(payload / "runtime", "win-x64")
    required = [
        payload / "runtime" / "python.exe",
        payload / "runtime" / "pythonw.exe",
        site / "fastapi" / "__init__.py",
        site / "uvicorn" / "__init__.py",
        site / "dettato" / "__init__.py",
        payload / "app" / "web" / "dist" / "index.html",
        payload / "app" / "web" / "node_modules" / "@coderline" / "alphatab"
        / "package.json",
        payload / "scripts" / "launch_app.py",
        payload / "scripts" / "components.py",
    ]
    if variant == "offline":
        required += [
            site / "torch" / "__init__.py",
            site / "torchaudio" / "__init__.py",
            site / "demucs" / "__init__.py",
            site / "beat_this" / "__init__.py",
            payload / "bin" / "node.exe",
            payload / "bin" / "ffmpeg.exe",
            payload / "models" / "huggingface" / "hub",
        ]
    missing = [str(p) for p in required if not p.exists()]
    if missing:
        raise SystemExit("Windows payload is missing:\n  " + "\n  ".join(missing))
    if variant == "offline":
        dlls = list((site / "torch" / "lib").glob("*.dll"))
        if len(dlls) < 10:
            raise SystemExit(
                f"torch/lib has only {len(dlls)} DLL(s); CUDA runtime looks incomplete"
            )
        extra = f", {len(dlls)} torch DLLs"
    else:
        extra = ""
    log(
        f"windows payload: {dir_size(payload) // (1024 * 1024)} MB, "
        f"{variant}{extra}"
    )


def zip_tree(source: Path, dest: Path, *, delete_after: bool = False) -> None:
    """Zip a directory tree.

    ``delete_after`` removes each source file once it is in the archive. The
    Windows CUDA payload is ~4.5GB and the zip another ~2.6GB; deleting as we
    go keeps the peak near the payload size on small build machines.
    """
    log(f"zip {source.name} -> {dest.name}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as zf:
        for path in sorted(source.rglob("*")):
            if not path.is_file():
                continue
            zf.write(path, path.relative_to(source.parent))
            if delete_after:
                path.unlink(missing_ok=True)
    if delete_after:
        shutil.rmtree(source, ignore_errors=True)


def make_dmg(app: Path, dest: Path) -> None:
    staging = WORK / "mac-arm64" / "dmg"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    shutil.move(str(app), str(staging / "XBass.app"))
    (staging / "Applications").symlink_to("/Applications")
    (staging / "使用说明.txt").write_text(README_MAC, encoding="utf-8")
    log(f"dmg {dest.name}")
    run(
        [
            "hdiutil",
            "create",
            "-volname",
            "XBass",
            "-srcfolder",
            str(staging),
            "-ov",
            "-format",
            "UDZO",
            str(dest),
        ]
    )
    shutil.rmtree(staging, ignore_errors=True)


def sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def write_manifest(
    target: str, gpu: str, artifacts: list[Path], build_version: str, variant: str = "slim"
) -> None:
    manifest = {
        "name": "XBass",
        "version": build_version,
        "target": target,
        "variant": variant,
        "gpu": gpu,
        "components": "first-run" if variant == "slim" else "bundled",
        "builtAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "python": PBS_PY,
        "node": NODE_VERSION,
        "torch": "first-run" if variant == "slim" else (
            TORCH_MAC if target == "mac-arm64" else TORCH_WIN
        ),
        "artifacts": [
            {
                "name": p.name,
                "bytes": p.stat().st_size,
                "sha256": sha256(p),
            }
            for p in artifacts
        ],
    }
    (OUT / f"manifest-{target}-{variant}.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    lines = [f"{sha256(p)}  {p.name}" for p in artifacts]
    (OUT / f"SHA256SUMS-{target}-{variant}.txt").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )


# --------------------------------------------------------------------------- smoke test


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _get(url: str, timeout: float = 2.0) -> int | None:
    import urllib.request

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as response:
            return int(response.status)
    except Exception:  # noqa: BLE001
        return None


def _read(url: str, timeout: float = 2.0) -> str | None:
    import urllib.request

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as response:
            return response.read().decode("utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return None


def check_node_gp7(
    payload: Path, home: Path, env: dict[str, str], node: Path | None = None
) -> None:
    """Run the packaged headless exporter and verify the GP7 footer landed."""
    node_bin = node or shutil.which("node")
    if not node_bin:
        raise SystemExit("node is required to smoke-test the packaged GP7 exporter")
    tex = home / "smoke.alphatex"
    tex.write_text(
        '\\title "Smoke" \\artist "XBass" . \\tempo 120 \\ts 4 4 \\ks cmajor\n'
        ":4 0.6 3.3 8.3 8.3\n",
        encoding="utf-8",
    )
    gp = home / "smoke.gp"
    subprocess.run(
        [
            str(node_bin),
            str(payload / "app" / "web" / "scripts" / "alphatex-to-gp7.mjs"),
            str(tex),
            str(gp),
        ],
        cwd=payload / "app" / "web",
        env=env,
        check=True,
        timeout=120,
    )
    if not gp.is_file() or gp.stat().st_size < 100:
        raise SystemExit("node GP7 export produced no file")
    import zipfile

    with zipfile.ZipFile(gp) as archive:
        names = set(archive.namelist())
        if "Content/BinaryStylesheet" not in names:
            raise SystemExit("node GP7 export missing BinaryStylesheet")
        gpif = archive.read("Content/score.gpif").decode("utf-8", errors="replace")
        if "PageFooter" not in gpif or "GPVersion>7<" not in gpif:
            raise SystemExit("node GP7 export missing GP7 footer")


def smoke_mac(payload: Path, variant: str = "slim") -> None:
    log(f"smoke test (backend + static + model load, {variant})")
    home = WORK / "smoke-home"
    shutil.rmtree(home, ignore_errors=True)
    home.mkdir(parents=True)
    env = os.environ.copy()
    env["XBASS_HOME"] = str(home)
    if variant == "offline":
        env["HF_HOME"] = str(payload / "models" / "huggingface")
        env["HF_HUB_OFFLINE"] = "1"
        env["PATH"] = f"{payload / 'bin'}:{env.get('PATH', '')}"
    env["PYTHONUNBUFFERED"] = "1"
    port = _free_port()
    python = payload / "runtime" / "bin" / "python3"
    logfile = home / "smoke.log"
    with logfile.open("wb") as logfh:
        proc = subprocess.Popen(
            [
                str(python),
                "-m",
                "uvicorn",
                "main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            cwd=payload / "app" / "backend",
            env=env,
            stdout=logfh,
            stderr=subprocess.STDOUT,
        )
    try:
        deadline = time.time() + 90
        ok = False
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            if _get(f"http://127.0.0.1:{port}/api/health"):
                ok = True
                break
            time.sleep(0.5)
        if not ok:
            tail = logfile.read_text("utf-8", errors="replace")[-4000:]
            raise SystemExit(f"packaged backend failed to start:\n{tail}")
        if _get(f"http://127.0.0.1:{port}/") != 200:
            raise SystemExit("packaged backend does not serve the frontend")

        if variant == "slim":
            status = json.loads(
                _read(f"http://127.0.0.1:{port}/api/setup/status") or "{}"
            )
            if not status.get("packaged"):
                raise SystemExit("slim build did not report packaged mode")
            if status.get("ready"):
                raise SystemExit("empty XBASS_HOME should need first-run setup")
            code = (
                "import fastapi, uvicorn, mido, psutil;"
                "print('core-ok')"
            )
            subprocess.run(
                [str(python), "-c", code], cwd=payload, env=env, check=True, timeout=120
            )
            check_node_gp7(payload, home, env)
        else:
            checks = {
                "demucs": (
                    "from demucs.pretrained import get_model; "
                    "get_model('htdemucs'); print('ok')"
                ),
                "dettato": (
                    "from dettato.pipeline import Dettato; "
                    "Dettato.from_pretrained('cpu'); print('ok')"
                ),
                "beat": (
                    "import sys; sys.path.insert(0, 'scripts'); "
                    "from detect_tempo import resolve_checkpoint; "
                    "from beat_this.inference import Audio2Beats; "
                    "p = resolve_checkpoint(None); "
                    "Audio2Beats(checkpoint_path=p, device='cpu', dbn=False); print('ok')"
                ),
            }
            for name, code in checks.items():
                log(f"model check: {name}")
                subprocess.run(
                    [str(python), "-c", code],
                    cwd=payload,
                    env=env,
                    check=True,
                    timeout=600,
                )

            check_node_gp7(payload, home, env, node=payload / "bin" / "node")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(home, ignore_errors=True)
    log("smoke test passed")


# --------------------------------------------------------------------------- main


def check_size_gate(artifacts: list[Path], variant: str) -> None:
    """Gitee keeps a 100MB per-attachment limit on normal repositories."""
    if variant != "slim":
        return
    limit = 100 * 1024 * 1024
    oversized = [p for p in artifacts if p.stat().st_size > limit]
    if oversized:
        names = ", ".join(f"{p.name} ({p.stat().st_size // (1024 * 1024)} MB)" for p in oversized)
        raise SystemExit(
            f"slim artifacts exceed the 100MB Gitee limit: {names}\n"
            "Move more components to the first-run installer or use --variant offline."
        )


def build(target: str, formats: list[str], build_version: str, variant: str = "slim") -> list[Path]:
    gpu = "mps" if target == "mac-arm64" else "cuda"
    if variant == "slim":
        gpu = "auto"
    if target == "mac-arm64" and platform.system() != "Darwin":
        raise SystemExit("mac-arm64 packages can only be built on macOS")
    if target == "win-x64" and platform.system() != "Darwin" and os.name != "nt":
        raise SystemExit("win-x64 cross-builds are supported from macOS only")

    WORK.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)

    payload = assemble_payload(target, build_version, variant)
    log(f"payload: {dir_size(payload) // (1024 * 1024)} MB ({variant})")
    suffix = "" if variant == "slim" else f"-{gpu}"

    artifacts: list[Path] = []
    if target == "mac-arm64":
        smoke_mac(payload, variant)
        if "zip" in formats:
            # Build the .app first so the zip contains the real bundle.
            app = make_app(payload, build_version)
            sign_app(app)
            zip_path = OUT / f"XBass-{build_version}-mac-arm64{suffix}.zip"
            log(f"zip {zip_path.name}")
            run(
                [
                    "ditto",
                    "-c",
                    "-k",
                    "--keepParent",
                    "--norsrc",
                    "--noextattr",
                    str(app),
                    str(zip_path),
                ]
            )
            artifacts.append(zip_path)
        if "dmg" in formats:
            app = WORK / "mac-arm64" / "XBass.app"
            if not app.exists():
                app = make_app(payload, build_version)
                sign_app(app)
            dmg_path = OUT / f"XBass-{build_version}-mac-arm64{suffix}.dmg"
            make_dmg(app, dmg_path)
            artifacts.append(dmg_path)
    else:
        (payload / "XBass.cmd").write_text(WIN_LAUNCHER, encoding="utf-8")
        (payload / "XBass-debug.cmd").write_text(WIN_DEBUG, encoding="utf-8")
        (payload / "XBass-stop.cmd").write_text(WIN_STOP, encoding="utf-8")
        (payload / "使用说明.txt").write_text(README_WIN, encoding="utf-8")
        verify_windows_payload(payload, variant)
        if "zip" in formats:
            zip_path = OUT / f"XBass-{build_version}-win-x64{suffix}.zip"
            zip_tree(payload, zip_path, delete_after=True)
            artifacts.append(zip_path)
        if "exe" in formats:
            raise SystemExit("exe packaging is not implemented yet; use --formats zip")

    write_manifest(target, gpu, artifacts, build_version, variant)
    check_size_gate(artifacts, variant)
    for artifact in artifacts:
        log(f"{artifact.name}: {artifact.stat().st_size // (1024 * 1024)} MB")
    return artifacts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--target",
        choices=("mac-arm64", "win-x64"),
        default="mac-arm64" if platform.system() == "Darwin" else "win-x64",
    )
    parser.add_argument(
        "--formats",
        default="zip",
        help="comma separated: zip,dmg (mac) or zip (win)",
    )
    parser.add_argument(
        "--variant",
        choices=("slim", "offline"),
        default="slim",
        help="slim downloads components on first launch; offline bundles everything",
    )
    parser.add_argument("--version", default=None)
    parser.add_argument(
        "--keep-work",
        action="store_true",
        help="keep the intermediate payload directory",
    )
    args = parser.parse_args()
    build_version = args.version or version()
    formats = [part.strip() for part in args.formats.split(",") if part.strip()]
    log(f"XBass {build_version} -> {args.target} {args.variant} {formats}")
    try:
        build(args.target, formats, build_version, args.variant)
    finally:
        if not args.keep_work:
            shutil.rmtree(WORK, ignore_errors=True)
    log("done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
