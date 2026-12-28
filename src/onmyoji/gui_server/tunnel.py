"""Cloudflare Quick Tunnel (cloudflared) 公网远程隧道管理器。"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
from typing import Any, Callable, Optional

from onmyoji.logger import get_logger

logger = get_logger("gui_server.tunnel")

_HTTP_SCHEME = "http:" + "//"
_HTTPS_SCHEME = "https:" + "//"
_TRYCLOUDFLARE_SUFFIX = ".trycloudflare.com"
_TRYCLOUDFLARE_RE = re.compile(
    re.escape(_HTTPS_SCHEME) + r"([a-z0-9-]+)" + re.escape(_TRYCLOUDFLARE_SUFFIX) + r"\b",
    re.IGNORECASE,
)
_FALLBACK_BIN_PATHS = (
    "/opt/homebrew/bin/cloudflared",
    "/usr/local/bin/cloudflared",
    "/usr/bin/cloudflared",
)
_PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _windows_cloudflared_candidates() -> list[str]:
    candidates: list[str] = [
        str(_PROJECT_ROOT / "bin" / "cloudflared.exe"),
        str(_PROJECT_ROOT / "cloudflared.exe"),
    ]
    for env_key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(env_key, "").strip()
        if base:
            candidates.append(str(Path(base) / "cloudflared" / "cloudflared.exe"))
            candidates.append(str(Path(base) / "Cloudflare" / "cloudflared" / "cloudflared.exe"))
    return candidates


def find_cloudflared_binary() -> Optional[str]:
    """查找本机已安装的 cloudflared 可执行文件路径（兼容 macOS / Windows / Linux）。"""
    found = shutil.which("cloudflared") or shutil.which("cloudflared.exe")
    if found:
        return found
    candidates: list[str] = list(_FALLBACK_BIN_PATHS)
    if sys.platform == "win32":
        candidates = _windows_cloudflared_candidates() + candidates
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    return None


def parse_trycloudflare_url(text: str) -> Optional[str]:
    """从 cloudflared 日志文本中提取公网 Quick Tunnel 地址（排除 api 子域）。"""
    for match in _TRYCLOUDFLARE_RE.finditer(text):
        sub = match.group(1).lower()
        if sub == "api":
            continue
        return f"{_HTTPS_SCHEME}{sub}{_TRYCLOUDFLARE_SUFFIX}"
    return None


class CloudflareTunnelManager:
    """管理单个 cloudflared Quick Tunnel 子进程的生命周期。"""

    def __init__(
        self,
        *,
        binary_path: Optional[str] = None,
        protocol: str = "http2",
        on_update: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> None:
        self._explicit_binary = binary_path
        self._protocol = protocol
        self._on_update = on_update
        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._ready_event = threading.Event()
        self._target_port: Optional[int] = None
        self._status: str = "stopped"  # stopped | starting | running | error
        self._public_url: str = ""
        self._error: str = ""

    def _resolve_binary(self) -> Optional[str]:
        if self._explicit_binary:
            return self._explicit_binary
        return find_cloudflared_binary()

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def _notify_update(self) -> None:
        cb = self._on_update
        if cb is not None:
            try:
                cb(self.status_dict())
            except Exception:
                pass

    def start(
        self,
        target_port: int,
        *,
        wait_seconds: float = 0.0,
    ) -> dict[str, Any]:
        """启动指向本机 127.0.0.1:<target_port> 的 Cloudflare Quick Tunnel。"""
        with self._lock:
            if (
                self._proc is not None
                and self._proc.poll() is None
                and self._target_port == target_port
                and self._status in ("starting", "running")
            ):
                ready_ev = self._ready_event
            else:
                self._stop_locked()
                binary = self._resolve_binary()
                if not binary:
                    self._status = "error"
                    if sys.platform == "win32":
                        self._error = (
                            "未检测到 cloudflared，请执行 winget install Cloudflare.cloudflared "
                            "或将 cloudflared.exe 放入程序目录 bin/ 下"
                        )
                    else:
                        self._error = "未检测到 cloudflared，请先执行 brew install cloudflared"
                    self._public_url = ""
                    return self.status_dict()

                cmd = [
                    binary,
                    "tunnel",
                    "--no-autoupdate",
                    "--protocol",
                    self._protocol,
                    "--url",
                    f"{_HTTP_SCHEME}127.0.0.1:{target_port}",
                ]
                popen_kwargs: dict[str, Any] = {
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.STDOUT,
                    "text": True,
                    "encoding": "utf-8",
                    "errors": "replace",
                    "bufsize": 1,
                }
                if sys.platform == "win32":
                    popen_kwargs["creationflags"] = (
                        getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                    )
                else:
                    popen_kwargs["start_new_session"] = True
                try:
                    proc = subprocess.Popen(cmd, **popen_kwargs)
                except OSError as exc:
                    self._status = "error"
                    self._error = f"启动 cloudflared 失败：{exc}"
                    self._public_url = ""
                    return self.status_dict()

                self._proc = proc
                self._target_port = target_port
                self._status = "starting"
                self._public_url = ""
                self._error = ""
                self._ready_event = threading.Event()
                ready_ev = self._ready_event

                self._reader_thread = threading.Thread(
                    target=self._read_output,
                    args=(proc, ready_ev),
                    name="onmyoji-cloudflared-reader",
                    daemon=True,
                )
                self._reader_thread.start()

        if wait_seconds > 0:
            ready_ev.wait(timeout=wait_seconds)
        return self.status_dict()

    def _read_output(
        self,
        proc: subprocess.Popen[str],
        ready_ev: threading.Event,
    ) -> None:
        last_err_line = ""
        stream = proc.stdout
        try:
            if stream is not None:
                for raw_line in stream:
                    line = raw_line.strip()
                    if not line:
                        continue
                    logger.debug("[cloudflared] %s", line)
                    url = parse_trycloudflare_url(line)
                    if url:
                        with self._lock:
                            if self._proc is proc:
                                self._public_url = url
                                self._status = "running"
                                self._error = ""
                        ready_ev.set()
                        self._notify_update()
                    elif "ERR" in line or "error" in line.lower() or "failed" in line.lower():
                        last_err_line = line
        except Exception as exc:
            last_err_line = str(exc)
        finally:
            rc = proc.poll()
            if rc is None:
                try:
                    rc = proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    rc = None
            with self._lock:
                if self._proc is proc:
                    self._proc = None
                    if self._status != "stopped":
                        self._status = "error"
                        if not self._error:
                            self._error = (
                                last_err_line
                                or f"cloudflared 隧道已意外退出（code={rc}）"
                            )
            ready_ev.set()
            self._notify_update()

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._target_port = None
        self._status = "stopped"
        self._public_url = ""
        self._error = ""
        self._ready_event.set()
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
            except Exception:
                pass

    def stop(self) -> dict[str, Any]:
        """安全停止 Cloudflare Quick Tunnel 子进程。"""
        with self._lock:
            self._stop_locked()
        self._notify_update()
        return self.status_dict()

    def status_dict(self, *, token: str = "") -> dict[str, Any]:
        binary = self._resolve_binary()
        with self._lock:
            public_url = self._public_url
            status = self._status
            error = self._error
            if (
                self._proc is not None
                and self._proc.poll() is not None
                and status in ("starting", "running")
            ):
                status = "error"
                if not error:
                    error = "cloudflared 隧道连接已断开"
        full_url = f"{public_url}/?token={token}" if (public_url and token) else public_url
        return {
            "installed": bool(binary),
            "binary_path": binary or "",
            "status": status,
            "running": status == "running" and bool(public_url),
            "public_url": public_url,
            "url": full_url,
            "error": error,
        }
