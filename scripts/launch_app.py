#!/usr/bin/env python3
"""Open XBass in a standalone app-style browser window.

This is the development/portable launcher. It can:

  * reuse an already-running XBass backend of the same version;
  * start the backend, wait for /api/health, and serve the built frontend;
  * open Chrome/Edge with --app so there is no address bar or tab strip;
  * fall back to the default browser when no Chromium browser is installed;
  * stop a running backend (`--stop`), refusing while a job is running.

Examples:
  .venv/bin/python scripts/launch_app.py
  .venv/bin/python scripts/launch_app.py --url http://127.0.0.1:5173
  .venv/bin/python scripts/launch_app.py --dry-run
  .venv/bin/python scripts/launch_app.py --stop
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT / "app" / "backend"
WEB_DIST = ROOT / "app" / "web" / "dist"


def _default_home() -> Path | None:
    """Per-user data dir for a packaged build.

    ``--stop`` and manual ``runtime/bin/python3 scripts/launch_app.py`` runs do
    not inherit the launcher's ``XBASS_HOME``. Without this default they looked
    for ``server.json`` inside the app bundle, found nothing, and silently
    stopped nothing — the documented stop command lied to the user.
    """
    if not (ROOT / "runtime").is_dir():
        return None
    if platform.system() == "Darwin":
        return Path.home() / "Library" / "Application Support" / "XBass"
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or ""
        root = Path(base) if base else Path.home() / "AppData" / "Local"
        return root / "XBass"
    return None


def _app_version() -> str:
    marker = ROOT / "VERSION"
    try:
        if marker.is_file():
            text = marker.read_text(encoding="utf-8").strip()
            if text:
                return text
    except OSError:
        pass
    try:
        data = json.loads((ROOT / "app" / "web" / "package.json").read_text("utf-8"))
        return str(data.get("version") or "")
    except Exception:  # noqa: BLE001
        return ""


_HOME = (os.environ.get("XBASS_HOME") or "").strip()
if not _HOME:
    _derived = _default_home()
    if _derived is not None:
        _HOME = str(_derived)
        # uvicorn and its workers must inherit the same data directory.
        os.environ["XBASS_HOME"] = _HOME
HOME_DIR = Path(_HOME).expanduser() if _HOME else ROOT
CACHE_DIR = HOME_DIR / "cache" / "xbass-app" if _HOME else ROOT / ".cache" / "xbass-app"
STATE_FILE = CACHE_DIR / "server.json"
ICON_REFRESH_FILE = CACHE_DIR / "icon-refresh.json"
LSREGISTER = (
    "/System/Library/Frameworks/CoreServices.framework/Frameworks/"
    "LaunchServices.framework/Support/lsregister"
)
LOG_FILE = (
    (HOME_DIR / "logs" if _HOME else ROOT / "scripts" / "logs") / "app.log"
)
VERSION = _app_version()
PACKAGED = (ROOT / "runtime").is_dir()
VITE_URL = "http://127.0.0.1:5173"
HOST = "127.0.0.1"
# A freshly extracted package is a cold start: Windows Defender scans the 4800+
# files of ``runtime/`` on first execution, which pushed startup past 90s on a
# test machine and made the launcher abandon a perfectly healthy backend.
START_TIMEOUT = 240.0

# Localhost requests must not go through the user's HTTP proxy.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _ensure_streams() -> None:
    """pythonw.exe leaves ``sys.stdout``/``sys.stderr`` as None.

    Every bare ``print()`` then raises ``AttributeError`` and kills the launcher
    after the browser already opened (or, worse, before the backend starts).
    Point them at ``os.devnull``; user-facing diagnostics go through ``_say``,
    which mirrors into ``logs/app.log``.
    """
    for name in ("stdout", "stderr"):
        if getattr(sys, name, None) is None:
            try:
                setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
            except OSError:
                pass


_ensure_streams()


def _base(port: int) -> str:
    return f"http://{HOST}:{port}"


def _http_get(url: str, timeout: float = 1.5) -> tuple[int | None, bytes]:
    try:
        with _OPENER.open(url, timeout=timeout) as response:
            return int(response.status), response.read(8192)
    except Exception:  # noqa: BLE001
        return None, b""


def _health(port: int) -> dict[str, Any] | None:
    status, body = _http_get(f"{_base(port)}/api/health")
    if status != 200:
        return None
    try:
        data = json.loads(body)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict) or data.get("service") != "xbass":
        return None
    return data


def _has_ui(url: str) -> bool:
    status, body = _http_get(url.rstrip("/") + "/", timeout=2.0)
    return status == 200 and b'id="root"' in body


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        # SO_REUSEADDR on Windows lets a second socket bind an in-use port,
        # which makes the launcher think a busy port is free.
        if os.name != "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((HOST, port))
        except OSError:
            return False
    return True


def _pick_port(preferred: int | None = None, avoid: set[int] | None = None) -> int:
    avoid = avoid or set()
    if preferred is not None:
        return preferred
    for port in (8000, 8001, 8002):
        if port in avoid:
            continue
        if _port_free(port):
            return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((HOST, 0))
        return int(sock.getsockname()[1])


def _load_state() -> dict[str, Any]:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(data: dict[str, Any]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


# --------------------------------------------------------------------------- mac icon cache


def _mac_app_bundle() -> Path | None:
    """Return the enclosing .app bundle for a packaged macOS launch."""
    if platform.system() != "Darwin" or not PACKAGED:
        return None
    if ROOT.name != "Resources" or ROOT.parent.name != "Contents":
        return None
    bundle = ROOT.parent.parent
    return bundle if bundle.suffix == ".app" else None


def _icon_fingerprint(bundle: Path) -> str:
    icon = bundle / "Contents" / "Resources" / "XBass.icns"
    try:
        stat = icon.stat()
        return f"{VERSION}:{stat.st_size}:{stat.st_mtime_ns}"
    except OSError:
        return VERSION


def _read_icon_refresh_fingerprint() -> str:
    try:
        data = json.loads(ICON_REFRESH_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return str(data.get("fingerprint") or "")
    except Exception:  # noqa: BLE001
        pass
    return ""


def _remove_cache_path(path: Path) -> None:
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    except OSError:
        pass


def _run_quiet(cmd: list[str], timeout: float = 15.0) -> None:
    try:
        subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except Exception:  # noqa: BLE001
        pass


def _darwin_user_cache_dir() -> Path | None:
    try:
        out = subprocess.run(
            ["/usr/bin/getconf", "DARWIN_USER_CACHE_DIR"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if out.returncode == 0 and out.stdout.strip():
            path = Path(out.stdout.strip())
            if path.is_dir():
                return path
    except Exception:  # noqa: BLE001
        pass
    return None


def _refresh_mac_icon_cache() -> None:
    """Refresh LaunchServices/icon caches once after an app/icon update.

    The macOS app is installed by dragging the .app out of a DMG, so there is
    no installer script to invalidate the old icon. Finder/Launchpad/Dock can
    keep showing the previous icon for the same bundle id even after
    XBass.icns changed. Re-register this bundle and clear the per-user icon
    cache once per icon fingerprint (version + size + mtime), never on every
    launch. All failures are ignored so startup is never blocked.
    """
    bundle = _mac_app_bundle()
    if bundle is None:
        return
    fingerprint = _icon_fingerprint(bundle)
    if _read_icon_refresh_fingerprint() == fingerprint:
        return
    _say("检测到版本或图标变化，正在刷新 macOS 图标缓存…")
    try:
        os.utime(bundle, None)
    except OSError:
        pass
    _run_quiet([LSREGISTER, "-f", str(bundle)])
    # Launchpad/Apps reads the system-wide IconServices store in
    # /Library/Caches/com.apple.iconservices.store (owned by _iconservices, so
    # a normal user cannot delete it). Posting this launchd notification makes
    # iconservicesd clear it without sudo.
    _run_quiet(
        ["/usr/bin/notifyutil", "-p", "com.apple.iconservicesd.clearCache.immediately"],
        timeout=5.0,
    )
    time.sleep(0.4)
    # Stop the cache agent before deleting its store, otherwise it can write
    # stale entries back. Dock rebuilds its icon cache when it relaunches.
    _run_quiet(["/usr/bin/killall", "iconservicesagent"])
    _remove_cache_path(Path.home() / "Library" / "Caches" / "com.apple.iconservices.store")
    cache_dir = _darwin_user_cache_dir()
    if cache_dir is not None:
        for name in (
            "com.apple.dock.iconcache",
            "com.apple.iconservices",
            "com.apple.iconservicesagent",
        ):
            _remove_cache_path(cache_dir / name)
    _run_quiet(["/usr/bin/killall", "iconservicesagent"])
    _run_quiet(["/usr/bin/killall", "Dock"])
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = ICON_REFRESH_FILE.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(
                {"fingerprint": fingerprint, "refreshedAt": int(time.time())},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        tmp.replace(ICON_REFRESH_FILE)
    except OSError:
        pass


def _norm(value: Any) -> str:
    try:
        text = str(value or "").strip()
        if not text:
            return ""
        path = str(Path(text).expanduser().resolve())
        # Windows paths are case-insensitive; health may echo a differently
        # cased %LOCALAPPDATA% than the one this process sees.
        return path.lower() if os.name == "nt" else path
    except Exception:  # noqa: BLE001
        return str(value or "")


def _process_under_root(pid: int) -> bool:
    """True when ``pid`` was started from inside this app bundle/checkout."""
    if not pid:
        return False
    try:
        import psutil

        proc = psutil.Process(pid)
    except Exception:  # noqa: BLE001
        return False
    candidates: list[str] = []
    for getter in (proc.cwd, proc.exe):
        try:
            candidates.append(str(getter()))
        except Exception:  # noqa: BLE001
            continue
    root = _norm(ROOT)
    for candidate in candidates:
        path = _norm(candidate)
        if path and (path == root or path.startswith(root + os.sep)):
            return True
    return False


def _scan_backends(
    state: dict[str, Any], preferred: int | None = None
) -> list[tuple[int, str]]:
    """Classify every XBass backend listening on the ports we use.

    ``reuse``    same install and same version → just open the existing UI.
    ``restart``  shares our user data (or is the process we started before) but
                 comes from another build → stop it so the new code runs.
    ``foreign``  another install with its own data directory → leave it alone.
    """
    ports: list[int] = []
    if preferred is not None:
        ports.append(int(preferred))
    try:
        if state.get("port"):
            ports.append(int(state["port"]))
    except (TypeError, ValueError):
        pass
    # 8765 and 8003/8004 are never picked any more; they stay in the scan so a
    # backend left behind by an older build can still be reused or stopped.
    for port in (8000, 8001, 8002, 8003, 8004, 8765):
        if port not in ports:
            ports.append(port)

    try:
        state_port = int(state.get("port") or 0)
    except (TypeError, ValueError):
        state_port = 0
    owned = bool(state.get("owned"))

    found: list[tuple[int, str]] = []
    for port in ports:
        info = _health(port)
        if not info:
            continue
        same_root = bool(info.get("root")) and _norm(info.get("root")) == _norm(ROOT)
        same_home = bool(info.get("home")) and _norm(info.get("home")) == _norm(HOME_DIR)
        same_version = bool(VERSION) and (info.get("version") or "") == VERSION
        if same_root and same_version:
            kind = "reuse"
        elif same_root or same_home or (owned and state_port == port):
            kind = "restart"
        elif _process_under_root(_listener_pid(port) or 0):
            # Built before /api/health carried an identity: ask the OS whether
            # the listener came from *this* app bundle (restart an old packaged
            # backend) or from this source checkout (reuse the dev server).
            kind = "restart" if PACKAGED else "reuse"
        else:
            kind = "foreign"
        found.append((port, kind))
    return found


def _backend_python() -> Path:
    if os.name == "nt":
        candidate = BACKEND_DIR / ".venv" / "Scripts" / "python.exe"
    else:
        candidate = BACKEND_DIR / ".venv" / "bin" / "python"
    if candidate.is_file():
        return candidate
    return Path(sys.executable)


def _ensure_models() -> Path | None:
    """Copy bundled weights into the per-user data dir on first launch.

    Installed apps can live on a read-only volume (/Applications), and the
    Hugging Face cache needs a writable location. Source checkouts have no
    ``models/`` directory, so they keep using the repo cache untouched.
    """
    bundled = ROOT / "models" / "huggingface"
    if not (bundled / "hub").is_dir():
        return None
    if not _HOME:
        return bundled
    target = HOME_DIR / "models" / "huggingface"
    if (target / "hub").is_dir():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    print("准备内置模型（离线包首次启动，约 300MB）…")
    shutil.copytree(bundled, tmp, symlinks=False)
    tmp.replace(target)
    return target


def _alert(message: str) -> None:
    """Show a native error box when there is no terminal (packaged app)."""
    if not _HOME:
        return
    text = message.replace("\n", " ")[:800]
    try:
        if platform.system() == "Darwin":
            subprocess.run(
                [
                    "osascript",
                    "-e",
                    'display alert "XBass" message '
                    + json.dumps(text, ensure_ascii=False)
                    + " as critical",
                ],
                capture_output=True,
                timeout=30,
            )
        elif os.name == "nt":
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, text, "XBass", 0x10)
    except Exception:  # noqa: BLE001
        pass


def _start_backend(port: int) -> subprocess.Popen:
    python = _backend_python()
    cmd = [
        str(python),
        "-m",
        "uvicorn",
        "main:app",
        "--host",
        HOST,
        "--port",
        str(port),
    ]
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LOG_FILE.open("ab") as log:
        log.write(
            f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} "
            f"starting {_base(port)} =====\n".encode("utf-8")
        )
        log.flush()
        kwargs: dict[str, Any] = {
            "cwd": str(BACKEND_DIR),
            "stdin": subprocess.DEVNULL,
            "stdout": log,
            "stderr": subprocess.STDOUT,
        }
        if os.name == "nt":
            kwargs["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
            )
        else:
            kwargs["start_new_session"] = True
        return subprocess.Popen(cmd, **kwargs)


def _wait_for_health(port: int, proc: subprocess.Popen) -> bool:
    deadline = time.time() + START_TIMEOUT
    started = time.time()
    next_report = started + 10.0
    # ``XBass.cmd`` starts us with pythonw.exe, where sys.stdout is None.
    stream = getattr(sys, "stdout", None)
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        if _health(port):
            return True
        if stream is not None and stream.isatty() and time.time() >= next_report:
            print(f"等待后端就绪，已用 {int(time.time() - started)}s…", flush=True)
            next_report = time.time() + 10.0
        time.sleep(0.4)
    return False


def _say(message: str) -> None:
    """Report to the terminal *and* to app.log.

    ``XBass.cmd`` starts us with pythonw.exe, where ``sys.stdout`` is ``None`` and
    every ``print`` disappears: a user double-clicking the launcher saw "nothing
    happens" with an empty log.  Mirroring to the log makes such failures
    debuggable after the fact.
    """
    try:
        print(message, flush=True)
    except (AttributeError, ValueError, OSError):
        pass
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(f"[launcher] {message}\n")
    except OSError:
        pass


def _log_tail(lines: int = 40) -> str:
    try:
        content = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:  # noqa: BLE001
        return ""
    return "\n".join(content[-lines:])


def _browser_candidates() -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []

    def add(label: str, path: str | Path) -> None:
        candidate = Path(path)
        if candidate.is_file() and all(candidate != existing for _, existing in found):
            found.append((label, candidate))

    system = platform.system()
    if system == "Darwin":
        add("chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        add("edge", "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")
        add("chromium", "/Applications/Chromium.app/Contents/MacOS/Chromium")
        add("brave", "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser")
    elif system == "Windows":
        roots = [
            os.environ.get("PROGRAMFILES"),
            os.environ.get("PROGRAMFILES(X86)"),
            os.environ.get("LOCALAPPDATA"),
        ]
        for root in roots:
            if not root:
                continue
            add(
                "chrome",
                Path(root) / "Google" / "Chrome" / "Application" / "chrome.exe",
            )
            add(
                "edge",
                Path(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            )
            add(
                "brave",
                Path(root)
                / "BraveSoftware"
                / "Brave-Browser"
                / "Application"
                / "brave.exe",
            )
        for name in ("chrome", "chrome.exe", "msedge", "msedge.exe", "brave", "brave.exe"):
            path = shutil.which(name)
            if path:
                label = "chrome" if "chrome" in name else "edge" if "edge" in name else "brave"
                add(label, path)
    else:
        for name, label in (
            ("google-chrome", "chrome"),
            ("google-chrome-stable", "chrome"),
            ("chromium", "chromium"),
            ("chromium-browser", "chromium"),
            ("microsoft-edge", "edge"),
            ("microsoft-edge-stable", "edge"),
            ("brave-browser", "brave"),
        ):
            path = shutil.which(name)
            if path:
                add(label, path)
    return found


def _find_browser(choice: str) -> tuple[str, Path] | None:
    if choice == "default":
        return None
    candidates = _browser_candidates()
    if choice == "auto":
        return candidates[0] if candidates else None
    for label, path in candidates:
        if label == choice:
            return label, path
    return None


def _open_app(url: str, args: argparse.Namespace) -> int:
    selected = _find_browser(args.browser)
    if selected is None:
        if args.browser not in ("auto", "default"):
            print(f"未找到 {args.browser}，改用默认浏览器。")
        print(f"打开默认浏览器：{url}")
        if not args.dry_run:
            webbrowser.open(url)
        return 0

    label, browser = selected
    profile = CACHE_DIR / "browser-profile"
    profile.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(browser),
        f"--app={url}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-mode",
        "--window-size=1280,900",
    ]
    if args.dry_run:
        print(shlex.join(cmd))
        return 0

    # Detach the browser and close its stdio: otherwise a caller that captures
    # our output (CI, a shell pipeline, a packaged launcher) waits forever for
    # a pipe the browser keeps open.
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(cmd, **kwargs)
    except OSError as exc:
        print(f"无法启动 {label}：{exc}；改用默认浏览器。")
        webbrowser.open(url)
        return 0
    print(f"已用 {label} 打开：{url}")
    return 0


def _active_jobs(port: int) -> list[dict[str, Any]]:
    status, body = _http_get(f"{_base(port)}/api/jobs?limit=50", timeout=2.0)
    if status != 200:
        return []
    try:
        data = json.loads(body)
    except Exception:  # noqa: BLE001
        return []
    jobs = data.get("jobs") if isinstance(data, dict) else data
    if not isinstance(jobs, list):
        return []
    return [
        job
        for job in jobs
        if isinstance(job, dict) and job.get("status") in ("queued", "running")
    ]


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        import psutil

        proc = psutil.Process(pid)
        return proc.status() != psutil.STATUS_ZOMBIE
    except Exception:  # noqa: BLE001
        pass
    if os.name == "nt":
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _terminate_pid(pid: int, port: int) -> None:
    if os.name == "nt":
        # ``text=True`` decodes with the locale encoding; XBass.cmd exports
        # PYTHONUTF8=1, so the GBK output of taskkill raised UnicodeDecodeError.
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            text=True,
            errors="replace",
        )
        deadline = time.time() + 8.0
        while time.time() < deadline:
            if _health(port) is None and not _pid_alive(pid):
                return
            time.sleep(0.25)
        return

    # ``_start_backend`` puts the server in its own session, so signalling the
    # process group also stops any child uvicorn may have spawned.
    try:
        group = os.getpgid(pid)
    except ProcessLookupError:
        return
    signal_group = group == pid

    def send(sig: int) -> None:
        try:
            if signal_group:
                os.killpg(pid, sig)
            else:
                os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            pass

    send(signal.SIGTERM)
    deadline = time.time() + 8.0
    while time.time() < deadline:
        # Wait for the port *and* the pid: uvicorn closes the socket early in
        # shutdown, and a relaunch started a moment later would otherwise find
        # a half-dead process still holding the data directory.
        if _health(port) is None and not _pid_alive(pid):
            return
        time.sleep(0.25)
    send(signal.SIGKILL)


def _listener_pid(port: int) -> int | None:
    """PID listening on ``port``, or None when it cannot be determined.

    ``psutil.net_connections()`` raises ``AccessDenied`` on macOS as soon as
    *any* socket belongs to a process it may not inspect, so macOS goes through
    ``lsof`` (same user, no privileges) and Windows through ``netstat``.
    """
    if platform.system() == "Darwin":
        try:
            out = subprocess.run(
                ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
                capture_output=True,
                text=True,
                timeout=8,
            ).stdout
        except Exception:  # noqa: BLE001
            return None
        for line in out.splitlines():
            line = line.strip()
            if line.isdigit():
                return int(line)
        return None
    if os.name == "nt":
        try:
            import psutil

            for conn in psutil.net_connections(kind="tcp"):
                if (
                    conn.status == psutil.CONN_LISTEN
                    and conn.laddr
                    and int(conn.laddr.port) == int(port)
                    and conn.pid
                ):
                    return int(conn.pid)
        except Exception:  # noqa: BLE001
            pass
        try:
            out = subprocess.run(
                ["netstat", "-ano", "-p", "tcp"],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=10,
            ).stdout
        except Exception:  # noqa: BLE001
            return None
        for line in out.splitlines():
            parts = line.split()
            if (
                len(parts) >= 5
                and parts[0].upper() == "TCP"
                and parts[1].endswith(f":{port}")
                and parts[3].upper() == "LISTENING"
                and parts[4].isdigit()
            ):
                return int(parts[4])
        return None
    try:
        import psutil

        for conn in psutil.net_connections(kind="tcp"):
            if (
                conn.status == psutil.CONN_LISTEN
                and conn.laddr
                and int(conn.laddr.port) == int(port)
                and conn.pid
            ):
                return int(conn.pid)
    except Exception:  # noqa: BLE001
        return None
    return None


def _is_xbass_process(pid: int) -> bool:
    """Guard against killing an unrelated process that recycled our old pid."""
    try:
        import psutil

        proc = psutil.Process(pid)
        cmdline = " ".join(proc.cmdline()).lower()
    except Exception:  # noqa: BLE001
        return False
    if "launch_app.py" in cmdline:
        return True
    if "uvicorn" in cmdline and "main:app" in cmdline:
        return True
    try:
        import psutil

        cwd = _norm(psutil.Process(pid).cwd())
    except Exception:  # noqa: BLE001
        return False
    root = _norm(ROOT)
    return bool(cwd) and (cwd == root or cwd.startswith(root + os.sep))


def _kill_backend(port: int, state: dict[str, Any]) -> bool:
    """Stop the backend serving ``port``; True when it is gone afterwards."""
    pid = _listener_pid(port)
    if pid is None:
        try:
            if int(state.get("port") or 0) == port:
                pid = int(state.get("pid") or 0) or None
        except (TypeError, ValueError):
            pid = None
    if not pid:
        return _health(port) is None
    if _health(port) is not None and not _is_xbass_process(pid):
        return False
    _terminate_pid(pid, port)
    return _health(port) is None


def _own_backends(ports: list[int]) -> list[int]:
    """Live ports that belong to this install (never another copy)."""
    own: list[int] = []
    for port in ports:
        info = _health(port)
        if not info:
            continue
        same_root = bool(info.get("root")) and _norm(info.get("root")) == _norm(ROOT)
        same_home = bool(info.get("home")) and _norm(info.get("home")) == _norm(HOME_DIR)
        if same_root or same_home:
            own.append(port)
        elif _process_under_root(_listener_pid(port) or 0):
            own.append(port)
    return own


def _stop(args: argparse.Namespace) -> int:
    state = _load_state()
    ports: list[int] = []
    try:
        if int(state.get("port") or 0):
            ports.append(int(state["port"]))
    except (TypeError, ValueError):
        pass
    # Same legacy scan as _scan_backends: stopping must still find backends
    # that older builds started on 8003/8004/8765.
    for port in (8000, 8001, 8002, 8003, 8004, 8765):
        if port not in ports:
            ports.append(port)

    live = [port for port in ports if _health(port)]
    if not live:
        if STATE_FILE.exists():
            STATE_FILE.unlink(missing_ok=True)
        print("XBass 后台服务没有在运行。")
        return 0

    # Never stop another copy of XBass that is running with its own data dir.
    targets = _own_backends(ports)
    if not targets:
        try:
            state_port = int(state.get("port") or 0)
        except (TypeError, ValueError):
            state_port = 0
        if state_port in live:
            targets = [state_port]
        else:
            print(
                "检测到 XBass 后台服务，但它属于另一个安装目录，未停止。"
                f"（端口 {', '.join(str(port) for port in live)}）"
            )
            STATE_FILE.unlink(missing_ok=True)
            return 0

    for port in targets:
        active = _active_jobs(port)
        if active and not args.force:
            print(f"有 {len(active)} 个任务正在运行，未停止。需要强制停止请加 --force。")
            return 1

        pid = _listener_pid(port)
        if pid is None:
            try:
                if int(state.get("port") or 0) == port:
                    pid = int(state.get("pid") or 0) or 0
            except (TypeError, ValueError):
                pid = 0
        if not pid:
            print(f"端口 {port} 被占用，但查不到进程 pid，未能停止。")
            return 1
        if not _is_xbass_process(pid):
            print(f"端口 {port} 被其他程序占用（pid {pid}），未停止。")
            return 1
        _terminate_pid(pid, port)
        if _health(port) is not None:
            print(f"停止失败：{_base(port)} 仍有响应。")
            return 1
        print(f"已停止 XBass 后台服务（端口 {port}）。")
    STATE_FILE.unlink(missing_ok=True)
    return 0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Open XBass in an app-style browser window."
    )
    parser.add_argument(
        "--url",
        help="open this URL instead of starting/using the local backend",
    )
    parser.add_argument("--port", type=int, help="port to use when starting the backend")
    parser.add_argument(
        "--browser",
        choices=("auto", "chrome", "edge", "default"),
        default="auto",
        help="browser to use; auto picks Chrome/Edge/Chromium if installed",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print what would run without opening a window",
    )
    parser.add_argument(
        "--stop",
        action="store_true",
        help="stop the running XBass backend (any port it uses)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="with --stop: stop even if a job is running",
    )
    return parser.parse_args()


def _acquire_instance_lock() -> Any:
    """Exclusive lock so a double-click cannot start two backends.

    Two simultaneous launchers used to race: both saw a free port, both spawned
    uvicorn, one of them died with "address already in use" and the other one
    kept serving, which looked like a mysterious "process already exists".
    """
    path = CACHE_DIR / "instance.lock"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = path.open("a+b")
    except OSError:
        return None
    try:
        if os.name == "nt":
            import msvcrt

            # ``msvcrt.locking`` needs a byte to lock; an empty file makes it
            # fail with "Permission denied" on some Windows builds.
            handle.seek(0)
            handle.write(b"0")
            handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except OSError:
        handle.close()
        return None


def _attach(port: int, args: argparse.Namespace) -> int:
    base = _base(port)
    if _has_ui(base):
        url = base
    elif _has_ui(VITE_URL):
        url = VITE_URL
    else:
        print(f"后端已在 {base} 运行，但没有找到前端页面。")
        print("请先运行 `cd app/web && npm run build`，或用 --url 指定 Vite 地址。")
        return 1
    if args.dry_run:
        print(f"复用后端：{base}")
    else:
        print(f"复用已在运行的后端：{base}")
    return _open_app(url, args)


def _wait_for_any(ports: list[int], timeout: float) -> int | None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        for port in ports:
            if _health(port):
                return port
        time.sleep(0.4)
    return None


def main() -> int:
    args = _parse_args()
    if args.stop:
        return _stop(args)
    if not args.dry_run:
        _refresh_mac_icon_cache()

    if args.url:
        return _open_app(args.url, args)

    state = _load_state()
    found = _scan_backends(state, args.port)
    reuse = next((port for port, kind in found if kind == "reuse"), None)
    if reuse is not None:
        return _attach(reuse, args)

    restart = next((port for port, kind in found if kind == "restart"), None)
    foreign = {port for port, kind in found if kind == "foreign"}
    if args.port is not None and args.port in foreign:
        print(f"端口 {args.port} 被另一个 XBass 实例占用，未打扰它。")
        return 1
    if (
        args.port is not None
        and args.port != restart
        and _health(args.port) is None
        and not _port_free(args.port)
    ):
        print(f"端口 {args.port} 已被其他程序占用。")
        return 1

    port = _pick_port(args.port, avoid=foreign)
    if restart is not None:
        port = restart
    if args.dry_run:
        print(f"将启动后端：{_base(port)}")
        return _open_app(_base(port), args)

    lock = _acquire_instance_lock()
    if lock is None:
        # Another launcher is booting; wait on anything it could have picked,
        # including ports only older builds used.
        picked = _wait_for_any(list(foreign) + [8000, 8001, 8002, 8003, 8004, 8765], 90.0)
        if picked is not None:
            return _attach(picked, args)
        _say("另一个 XBass 启动器正在启动后台服务，请稍后重试。")
        _alert("另一个 XBass 启动器正在启动，请稍后重试。")
        return 1

    if restart is not None:
        _say(f"检测到旧版后台服务（端口 {restart}），正在重启以加载新版本…")
        if not _kill_backend(restart, state):
            _say("旧后台服务未能停止，改用新的端口启动。")
            port = _pick_port(None, avoid=foreign | {restart})
        else:
            port = restart

    _say(f"启动 XBass 后端：{_base(port)}")
    models = _ensure_models()
    if models is not None:
        os.environ["HF_HOME"] = str(models)
    try:
        proc = _start_backend(port)
    except OSError as exc:
        _say(f"启动后端失败：{exc}")
        _alert(f"启动失败：{exc}")
        return 1
    if not _wait_for_health(port, proc):
        # Another process may have grabbed the port while we were booting.
        raced = _health(port)
        if raced is not None:
            _say(f"端口 {port} 已被另一个 XBass 实例接管，改为复用它。")
            return _attach(port, args)
        _say(
            f"后端启动失败：等待 {int(START_TIMEOUT)}s 仍未就绪"
            f"（pid={proc.pid}, rc={proc.poll()}）。日志末尾：\n" + _log_tail()
        )
        _alert("XBass 启动失败。\n\n" + _log_tail(12))
        try:
            proc.terminate()
        except Exception:  # noqa: BLE001
            pass
        return 1
    _say(f"后端已就绪：{_base(port)}")

    base = _base(port)
    if _has_ui(base):
        url = base
    elif _has_ui(VITE_URL):
        url = VITE_URL
    else:
        print("后端已启动，但前端页面未找到。")
        print("请先运行 `cd app/web && npm run build`。")
        _alert("前端页面缺失，请重新安装 XBass。")
        _terminate_pid(proc.pid, port)
        return 1

    _save_state(
        {
            "port": port,
            "pid": proc.pid,
            "owned": True,
            "url": url,
            "version": VERSION,
            "startedAt": int(time.time()),
        }
    )
    return _open_app(url, args)


if __name__ == "__main__":
    raise SystemExit(main())
