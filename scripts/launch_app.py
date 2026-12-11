#!/usr/bin/env python3
"""Open XBass in a standalone app-style browser window.

This is the development/portable launcher. It can:

  * reuse an already-running XBass backend;
  * start the backend, wait for /api/health, and serve the built frontend;
  * open Chrome/Edge with --app so there is no address bar or tab strip;
  * fall back to the default browser when no Chromium browser is installed;
  * stop the backend it started (`--stop`), refusing while a job is running.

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
_HOME = (os.environ.get("XBASS_HOME") or "").strip()
HOME_DIR = Path(_HOME).expanduser() if _HOME else ROOT
CACHE_DIR = HOME_DIR / "cache" / "xbass-app" if _HOME else ROOT / ".cache" / "xbass-app"
STATE_FILE = CACHE_DIR / "server.json"
LOG_FILE = (
    (HOME_DIR / "logs" if _HOME else ROOT / "scripts" / "logs") / "app.log"
)
VITE_URL = "http://127.0.0.1:5173"
HOST = "127.0.0.1"
# A freshly extracted package is a cold start: Windows Defender scans the 4800+
# files of ``runtime/`` on first execution, which pushed startup past 90s on a
# test machine and made the launcher abandon a perfectly healthy backend.
START_TIMEOUT = 240.0

# Localhost requests must not go through the user's HTTP proxy.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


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


def _pick_port(preferred: int | None = None) -> int:
    if preferred is not None:
        return preferred
    for port in (8000, 8001, 8002, 8765):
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


def _find_existing(
    state: dict[str, Any], preferred: int | None = None
) -> tuple[int, bool] | None:
    ports: list[int] = []
    if preferred is not None:
        ports.append(preferred)
    try:
        if state.get("port"):
            ports.append(int(state["port"]))
    except (TypeError, ValueError):
        pass
    for port in (8000, 8001, 8002, 8003, 8004, 8765):
        if port not in ports:
            ports.append(port)

    for port in ports:
        if _health(port):
            try:
                state_port = int(state.get("port") or 0)
            except (TypeError, ValueError):
                state_port = 0
            owned = bool(state.get("owned")) and state_port == port
            return port, owned
    return None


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
            if _health(port) is None:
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
        except ProcessLookupError:
            pass

    send(signal.SIGTERM)
    deadline = time.time() + 8.0
    while time.time() < deadline:
        if _health(port) is None:
            return
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.25)
    send(signal.SIGKILL)


def _stop(args: argparse.Namespace) -> int:
    state = _load_state()
    try:
        port = int(state.get("port") or 0)
    except (TypeError, ValueError):
        port = 0
    if not port:
        print("没有找到由启动器启动的 XBass 后端。")
        return 0
    if not state.get("owned"):
        print("当前后端不是由启动器启动的，未停止。")
        return 0
    if _health(port) is None:
        STATE_FILE.unlink(missing_ok=True)
        print("后端已经不在运行，已清理记录。")
        return 0

    active = _active_jobs(port)
    if active and not args.force:
        print(f"有 {len(active)} 个任务正在运行，未停止。需要强制停止请加 --force。")
        return 1

    pid = int(state.get("pid") or 0)
    if not pid:
        print("记录中没有 pid，无法停止。")
        return 1
    _terminate_pid(pid, port)
    STATE_FILE.unlink(missing_ok=True)
    print("已停止 XBass 后端。")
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
        help="stop the backend started by this launcher",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="with --stop: stop even if a job is running",
    )
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    if args.stop:
        return _stop(args)

    if args.url:
        return _open_app(args.url, args)

    state = _load_state()
    existing = _find_existing(state, args.port)
    if existing is not None:
        port, owned = existing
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
            print(f"复用后端：{base}（owned={owned}）")
        else:
            print(f"复用已在运行的后端：{base}")
        return _open_app(url, args)

    if args.port is not None and not _port_free(args.port):
        print(f"端口 {args.port} 已被占用。")
        return 1
    port = _pick_port(args.port)
    if args.dry_run:
        print(f"将启动后端：{_base(port)}")
        return _open_app(_base(port), args)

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
            "startedAt": int(time.time()),
        }
    )
    return _open_app(url, args)


if __name__ == "__main__":
    raise SystemExit(main())
