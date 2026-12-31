#!/usr/bin/env python3
"""Start the XBass dev servers (FastAPI + Vite) with one command.

Ports used to be confusing: the packaged app keeps a backend on :8000, so a
dev backend had to move to :8001 while Vite kept proxying ``/api`` to :8000 and
silently showed the packaged app. This script owns both processes:

  * picks a backend port that no other XBass install is using;
  * hands it to Vite through ``XBASS_API`` (``vite.config.ts`` reads it);
  * records both pids in ``.cache/xbass-dev/server.json`` and a log per process;
  * ``--status`` is read-only, ``--stop`` only kills what it started,
    ``--restart`` force-restarts the dev pair (including a repo Vite on 5173).

Examples:
  .venv/bin/python scripts/dev.py
  .venv/bin/python scripts/dev.py --background
  .venv/bin/python scripts/dev.py --status
  .venv/bin/python scripts/dev.py --restart
  .venv/bin/python scripts/dev.py --stop
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

# Sibling script: reuse the health probe / port helpers instead of duplicating
# the "is this port another copy of XBass" logic.
import launch_app as launcher  # noqa: E402

ROOT = launcher.ROOT
BACKEND_DIR = launcher.BACKEND_DIR
WEB_DIR = ROOT / "app" / "web"
CACHE_DIR = ROOT / ".cache" / "xbass-dev"
STATE_FILE = CACHE_DIR / "server.json"
BACKEND_LOG = CACHE_DIR / "backend.log"
VITE_LOG = CACHE_DIR / "vite.log"

HOST = "127.0.0.1"
WEB_PORT = 5173
WEB_URL = f"http://localhost:{WEB_PORT}"
CANDIDATE_PORTS = (8000, 8001, 8002)
START_TIMEOUT = 120.0
WEB_TIMEOUT = 90.0

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# --------------------------------------------------------------------------- #
# tiny helpers
# --------------------------------------------------------------------------- #


def _load_state() -> dict[str, Any]:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(data: dict[str, Any]) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def _http_status(url: str, timeout: float = 1.5) -> int | None:
    try:
        with _OPENER.open(url, timeout=timeout) as response:
            response.read(256)
            return int(response.status)
    except Exception:  # noqa: BLE001
        return None


def _state_port(state: dict[str, Any]) -> int:
    try:
        return int(state.get("port") or 0)
    except (TypeError, ValueError):
        return 0


def _same_install(info: dict[str, Any]) -> bool:
    same_root = bool(info.get("root")) and launcher._norm(info["root"]) == launcher._norm(ROOT)
    same_home = bool(info.get("home")) and launcher._norm(info["home"]) == launcher._norm(
        launcher.HOME_DIR
    )
    return same_root or same_home


def _listener_pid(port: int) -> int | None:
    try:
        return launcher._listener_pid(port)
    except Exception:  # noqa: BLE001
        return None


def _pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        # ``os.kill(pid, 0)`` on Windows calls TerminateProcess, not a probe!
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return False
            try:
                code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _cmdline(pid: int | None) -> str:
    if not pid:
        return ""
    try:
        import psutil

        return " ".join(psutil.Process(pid).cmdline())
    except Exception:  # noqa: BLE001
        return ""


def _cwd(pid: int | None) -> str:
    if not pid:
        return ""
    try:
        import psutil

        return str(psutil.Process(pid).cwd())
    except Exception:  # noqa: BLE001
        return ""


def _is_repo_vite(pid: int | None) -> bool:
    """True when ``pid`` is a Vite dev server started from this checkout."""
    if not pid:
        return False
    cmdline = _cmdline(pid)
    vite_bin = str(WEB_DIR / "node_modules" / ".bin" / "vite")
    if vite_bin in cmdline:
        return True
    web = launcher._norm(WEB_DIR)
    cwd = launcher._norm(_cwd(pid)) if _cwd(pid) else ""
    return bool(web and cwd) and (cwd == web or cwd.startswith(web + os.sep)) and "vite" in cmdline.lower()


def _is_repo_backend(pid: int | None) -> bool:
    if not pid:
        return False
    cmdline = _cmdline(pid)
    if "uvicorn" in cmdline and "main:app" in cmdline:
        cwd = launcher._norm(_cwd(pid)) if _cwd(pid) else ""
        backend = launcher._norm(BACKEND_DIR)
        if not cwd or cwd == backend or cwd.startswith(backend + os.sep):
            return True
    backend = launcher._norm(BACKEND_DIR)
    cwd = launcher._norm(_cwd(pid)) if _cwd(pid) else ""
    return bool(cwd) and (cwd == backend or cwd.startswith(backend + os.sep))


def _web_pid() -> int | None:
    """Pid listening on WEB_PORT, if any.

    Delegates to the launcher: ``psutil.net_connections()`` is unusable on
    macOS (AccessDenied as soon as another user's socket is in the table).
    """
    try:
        return launcher._listener_pid(WEB_PORT)
    except Exception:  # noqa: BLE001
        return None


def _tree_contains(pid: int | None, matcher) -> bool:
    if not pid:
        return False
    try:
        import psutil

        proc = psutil.Process(pid)
        return any(matcher(child.pid) for child in proc.children(recursive=True))
    except Exception:  # noqa: BLE001
        return False


def _terminate(pid: int | None, label: str, expect: str) -> bool:
    """Stop ``pid`` and its children. ``expect`` is ``web`` or ``backend``.

    Returns True only when something was actually killed. The extra identity
    check keeps a recycled pid (state file from an old run) from killing an
    unrelated process.
    """
    matcher = _is_repo_vite if expect == "web" else _is_repo_backend
    # Check the command line before any liveness/termination call: a recycled
    # PID must never be signalled just because it is alive.
    matches = matcher(pid) or _tree_contains(pid, matcher)
    if not matches or not _pid_alive(pid):
        return False
    assert pid is not None
    try:
        import psutil

        proc = psutil.Process(pid)
        procs = proc.children(recursive=True) + [proc]
        for item in procs:
            try:
                item.terminate()
            except psutil.Error:
                pass
        _, alive = psutil.wait_procs(procs, timeout=8)
        for item in alive:
            try:
                item.kill()
            except psutil.Error:
                pass
        print(f"已停止 {label}（pid {pid}）")
        return True
    except ImportError:
        pass
    except Exception:  # noqa: BLE001
        return False

    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            if hasattr(os, "killpg"):
                os.killpg(os.getpgid(pid), sig)
            else:
                os.kill(pid, sig)
        except OSError:
            return False
        for _ in range(80):
            if not _pid_alive(pid):
                print(f"已停止 {label}（pid {pid}）")
                return True
            time.sleep(0.1)
    return False


# --------------------------------------------------------------------------- #
# status / stop
# --------------------------------------------------------------------------- #


def _status() -> int:
    state = _load_state()
    ports: list[int] = []
    for port in CANDIDATE_PORTS + (_state_port(state),):
        if port and port not in ports:
            ports.append(port)

    rows: list[str] = []
    for port in ports:
        info = launcher._health(port)
        if not info:
            rows.append(f"  {HOST}:{port:<5} 空闲")
            continue
        kind = "本仓库" if _same_install(info) else "其他 XBass 安装"
        rows.append(
            f"  {HOST}:{port:<5} {kind}  root={info.get('root') or '?'}  "
            f"home={info.get('home') or '?'}  pid={_listener_pid(port) or '?'}"
        )

    web_pid = _web_pid()
    if web_pid:
        kind = "本仓库 Vite" if _is_repo_vite(web_pid) else "其他程序"
        rows.append(f"  {WEB_URL:<21} {kind}  pid={web_pid}")
    else:
        rows.append(f"  {WEB_URL:<21} 未运行")

    if state:
        rows.append(
            f"  记录：api={state.get('api')} web={state.get('web')} "
            f"pids={state.get('backendPid')}/{state.get('vitePid')}"
        )
    print("XBass 端口占用：")
    print("\n".join(rows))
    return 0


def _stop() -> int:
    state = _load_state()
    stopped = False

    vite_pid = state.get("vitePid")
    if isinstance(vite_pid, int):
        stopped |= _terminate(vite_pid, "Vite", "web")
    backend_pid = state.get("backendPid")
    if isinstance(backend_pid, int):
        stopped |= _terminate(backend_pid, "后端", "backend")

    # State file missing or stale: clean up this checkout's own processes.
    current_web = _web_pid()
    if _is_repo_vite(current_web):
        stopped |= _terminate(current_web, "Vite", "web")

    state_port = _state_port(state)
    for port in [state_port, *CANDIDATE_PORTS]:
        if not port or not launcher._health(port):
            continue
        info = launcher._health(port) or {}
        if not _same_install(info):
            continue
        pid = _listener_pid(port)
        if _terminate(pid, f"后端 :{port}", "backend"):
            stopped = True
        else:
            launcher._kill_backend(port, {})
            stopped = True

    STATE_FILE.unlink(missing_ok=True)
    print("开发环境已停止。" if stopped else "没有找到由本脚本启动的开发环境。")
    return 0


# --------------------------------------------------------------------------- #
# start
# --------------------------------------------------------------------------- #


def _pick_port(avoid: set[int]) -> int:
    for port in CANDIDATE_PORTS:
        if port in avoid:
            continue
        if launcher._port_free(port):
            return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((HOST, 0))
        return int(sock.getsockname()[1])


def _backend_python() -> str:
    candidate = BACKEND_DIR / ".venv" / (
        "Scripts/python.exe" if os.name == "nt" else "bin/python"
    )
    if candidate.is_file():
        return str(candidate)
    return sys.executable


def _spawn(cmd: list[str], cwd: Path, env: dict[str, str], log_path: Path) -> subprocess.Popen[bytes]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    else:
        kwargs["start_new_session"] = True
    with open(log_path, "wb") as log:
        return subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            **kwargs,
        )


def _log_tail(path: Path, lines: int = 12) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(text[-lines:])


def _wait_health(port: int, proc: subprocess.Popen[bytes], timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        info = launcher._health(port)
        if info and _same_install(info):
            return True
        if proc.poll() is not None:
            return False
        time.sleep(0.4)
    return False


def _wait_web(proc: subprocess.Popen[bytes], timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _http_status(WEB_URL + "/") == 200:
            return True
        if proc.poll() is not None:
            return False
        time.sleep(0.4)
    return False


def _wait_until(predicate, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.2)
    return False


def _choose_backend_port(state: dict[str, Any]) -> tuple[int, bool]:
    """Return ``(port, reuse_existing)`` for the dev backend."""
    port = _state_port(state)
    info = launcher._health(port) if port else None
    if info and _same_install(info):
        return port, True
    # A backend someone started by hand for this checkout is better reused than
    # started a second time on another port.
    for candidate in CANDIDATE_PORTS:
        health = launcher._health(candidate)
        if health and _same_install(health):
            return candidate, True
    foreign = {
        candidate
        for candidate in CANDIDATE_PORTS
        if (info := launcher._health(candidate)) and not _same_install(info)
    }
    return _pick_port(foreign), False


def _start(args: argparse.Namespace) -> int:
    state = _load_state()
    port, reuse = _choose_backend_port(state)
    api_url = f"http://{HOST}:{port}"

    if args.dry_run:
        if reuse:
            print(f"将复用后端：{api_url}")
        else:
            cmd = [
                _backend_python(),
                "-m",
                "uvicorn",
                "main:app",
                "--reload",
                "--host",
                HOST,
                "--port",
                str(port),
            ]
            print(f"将启动后端：{' '.join(cmd)}  (cwd={BACKEND_DIR})")
        print(f"将启动前端：npm run dev  (cwd={WEB_DIR}, XBASS_API={api_url})")
        print(f"入口：{WEB_URL}")
        return 0

    if args.restart:
        # A just-killed Vite can hold the socket for a moment.
        _wait_until(lambda: _web_pid() is None, 8.0)

    web_pid = _web_pid()
    if web_pid:
        print(
            f"端口 {WEB_PORT} 已被占用（pid {web_pid}）。\n"
            "如果它是旧的开发服务器，用 `scripts/dev.py --restart` 强制重启。"
        )
        return 1

    backend_proc: subprocess.Popen[bytes] | None = None
    if reuse:
        print(f"复用已在运行的后端：{api_url}")
    else:
        env = os.environ.copy()
        env["XBASS_API"] = api_url
        cmd = [
            _backend_python(),
            "-m",
            "uvicorn",
            "main:app",
            "--reload",
            "--host",
            HOST,
            "--port",
            str(port),
        ]
        print(f"启动后端：{api_url}  （日志 {BACKEND_LOG.relative_to(ROOT)}）")
        backend_proc = _spawn(cmd, BACKEND_DIR, env, BACKEND_LOG)
        if not _wait_health(port, backend_proc, START_TIMEOUT):
            print(
                f"后端启动失败（pid={backend_proc.pid}, rc={backend_proc.poll()}）。"
                f"日志末尾：\n{_log_tail(BACKEND_LOG)}"
            )
            _terminate(backend_proc.pid, "后端", "backend")
            return 1

    npm = shutil.which("npm")
    if not npm:
        print("找不到 npm，请先安装 Node 18+ 或把它加入 PATH。")
        if backend_proc is not None:
            _terminate(backend_proc.pid, "后端", "backend")
        return 1

    env = os.environ.copy()
    env["XBASS_API"] = api_url
    print(f"启动前端：{WEB_URL}  （/api → {api_url}，日志 {VITE_LOG.relative_to(ROOT)}）")
    vite_proc = _spawn([npm, "run", "dev"], WEB_DIR, env, VITE_LOG)

    if not _wait_web(vite_proc, WEB_TIMEOUT):
        print(f"Vite 启动失败（pid={vite_proc.pid}）。日志末尾：\n{_log_tail(VITE_LOG)}")
        _terminate(vite_proc.pid, "Vite", "web")
        if backend_proc is not None:
            _terminate(backend_proc.pid, "后端", "backend")
        return 1

    _save_state(
        {
            "root": str(ROOT),
            "home": str(launcher.HOME_DIR),
            "port": port,
            "api": api_url,
            "web": WEB_URL,
            "backendPid": backend_proc.pid if backend_proc else state.get("backendPid"),
            "vitePid": _web_pid() or vite_proc.pid,
            "npmPid": vite_proc.pid,
            "startedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
    )

    print()
    if args.background:
        print(f"XBass 开发环境已在后台运行：{WEB_URL}")
        print(f"  后端 {api_url}   前端 {WEB_URL}")
        print("  可以关闭终端；用 --status 查看，--stop 停止。")
        return 0
    print(f"XBass 开发环境已就绪：{WEB_URL}")
    print(f"  后端 {api_url}   前端 {WEB_URL}")
    print("  Ctrl-C 停止两端；另开终端用 --status / --stop 管理。")

    try:
        while True:
            if vite_proc.poll() is not None:
                print(f"Vite 已退出（rc={vite_proc.returncode}）。")
                break
            if backend_proc is not None and backend_proc.poll() is not None:
                print(f"后端已退出（rc={backend_proc.returncode}）。")
                break
            time.sleep(0.5)
    except KeyboardInterrupt:
        print()
    finally:
        _terminate(vite_proc.pid, "Vite", "web")
        if backend_proc is not None:
            _terminate(backend_proc.pid, "后端", "backend")
        STATE_FILE.unlink(missing_ok=True)
    return 0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="一条命令启动 XBass 开发环境（后端 + Vite，端口自动收敛）"
    )
    parser.add_argument("--status", action="store_true", help="只看端口占用，不动任何进程")
    parser.add_argument("--stop", action="store_true", help="停止开发环境（状态丢失时按端口清理本仓库后端）")
    parser.add_argument("--restart", action="store_true", help="强制重启（含本仓库的 Vite）")
    parser.add_argument(
        "--background",
        "-b",
        action="store_true",
        help="启动后立即返回，前后端在后台运行（用 --stop 停止）",
    )
    parser.add_argument("--dry-run", action="store_true", help="只打印将执行的命令")
    return parser.parse_args()


def main() -> int:
    # Keep the console useful when the caller redirects to a log file.
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:  # noqa: BLE001
        pass
    args = _parse_args()
    if args.status:
        return _status()
    if args.stop:
        return _stop()
    if args.restart:
        _stop()
    return _start(args)


if __name__ == "__main__":
    raise SystemExit(main())
