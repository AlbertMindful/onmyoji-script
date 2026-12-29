"""零依赖多线程 HTTP + SSE 服务端（支持本地桌面 GUI 与 Cloudflare 公网/局域网手机远程遥控）。"""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import ipaddress
import json
import mimetypes
from pathlib import Path
import queue
import re
import secrets
import socket
import subprocess
import sys
from typing import Any, Optional
from urllib.parse import parse_qs, unquote, urlparse

from onmyoji.gui_server.tunnel import CloudflareTunnelManager
from onmyoji.logger import get_logger

logger = get_logger("gui_server.http")

STATIC_DIR = Path(__file__).resolve().parent / "static"
DEFAULT_REMOTE_TOKEN_FILE = (
    Path(__file__).resolve().parents[3] / "configs" / "remote_token.txt"
)
_LOOPBACK_ADDRS = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1"})

_FAKE_PROXY_NET = ipaddress.IPv4Network("198.18.0.0/15")
_TAILSCALE_NET = ipaddress.IPv4Network("100.64.0.0/10")
_IGNORED_IFACE_PREFIXES = (
    "lo",
    "bridge",
    "vmnet",
    "vboxnet",
    "docker",
    "br-",
    "veth",
    "virbr",
    "awdl",
    "llw",
    "anpi",
    "ap",
    "gif",
    "stf",
    "vethernet",
    "vmware",
    "virtualbox",
    "wsl",
    "hyper-v",
    "loopback",
)


def _build_url(host: str, port: int, *, token: Optional[str] = None) -> str:
    base = f"http:{'//'}{host}:{port}"
    if token:
        return f"{base}/?token={token}"
    return base


_IGNORED_IFACE_CONTAINS = (
    "vethernet",
    "vmware",
    "virtualbox",
    "wsl",
    "hyper-v",
    "loopback",
)


def _classify_ipv4(
    ip_str: str, iface: str = ""
) -> Optional[tuple[int, str, str]]:
    """过滤无效/代理虚拟/VM 网桥 IP，返回 (优先级, kind, 中文标签)。"""
    clean_iface = iface.strip().rstrip(":").lower()
    if clean_iface and (
        clean_iface.startswith(_IGNORED_IFACE_PREFIXES)
        or any(token in clean_iface for token in _IGNORED_IFACE_CONTAINS)
    ):
        return None
    try:
        addr = ipaddress.IPv4Address(ip_str.strip())
    except ipaddress.AddressValueError:
        return None
    if (
        addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_unspecified
        or ip_str.endswith(".255")
        or ip_str.startswith("255.")
    ):
        return None
    if addr in _FAKE_PROXY_NET:
        return None
    if addr in _TAILSCALE_NET:
        return (0, "tailscale", "Tailscale")
    if addr.is_private:
        return (1, "lan", "局域网")
    return (2, "other", "网络")


def _parse_ifconfig_output(text: str) -> list[tuple[str, str]]:
    results: list[tuple[str, str]] = []
    cur_iface = ""
    for line in text.splitlines():
        if line and not line[0].isspace() and ":" in line:
            cur_iface = line.split(":", 1)[0].strip()
            continue
        m = re.search(r"\binet\s+(\d+\.\d+\.\d+\.\d+)\b", line)
        if m:
            results.append((cur_iface, m.group(1)))
    return results


def _parse_ip_addr_output(text: str) -> list[tuple[str, str]]:
    results: list[tuple[str, str]] = []
    cur_iface = ""
    for line in text.splitlines():
        m_if = re.match(r"^\d+:\s+([^:@\s]+)", line)
        if m_if:
            cur_iface = m_if.group(1).strip()
            continue
        m_ip = re.search(r"\binet\s+(\d+\.\d+\.\d+\.\d+)/", line)
        if m_ip:
            results.append((cur_iface, m_ip.group(1)))
    return results


def _parse_ipconfig_output(text: str) -> list[tuple[str, str]]:
    """解析 Windows `ipconfig` 输出（同时兼容中英文系统）。"""
    results: list[tuple[str, str]] = []
    cur_iface = ""
    for line in text.splitlines():
        if line and not line[0].isspace() and line.rstrip().endswith(":"):
            cur_iface = line.rstrip()[:-1].strip()
            continue
        if "IPv4" in line:
            m_ip = re.search(r":\s*(\d+\.\d+\.\d+\.\d+)", line)
            if m_ip:
                results.append((cur_iface, m_ip.group(1)))
    return results


def discover_remote_endpoints() -> list[dict[str, str]]:
    """探测本机可用于手机远程访问的 Tailscale 与局域网 IPv4 端点（自动过滤代理假 IP 与虚拟机网桥）。"""
    seen: dict[str, tuple[int, dict[str, str]]] = {}

    def _consider(ip: str, iface: str = "") -> None:
        classified = _classify_ipv4(ip, iface)
        if classified is None:
            return
        prio, kind, label = classified
        if ip not in seen or prio < seen[ip][0]:
            seen[ip] = (
                prio,
                {
                    "ip": ip,
                    "interface": iface,
                    "kind": kind,
                    "label": label,
                },
            )

    if sys.platform == "win32":
        cmds: tuple[tuple[list[str], Any], ...] = (
            (["ipconfig"], _parse_ipconfig_output),
        )
    else:
        cmds = (
            (["ifconfig"], _parse_ifconfig_output),
            (["ip", "-4", "addr"], _parse_ip_addr_output),
        )

    run_kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "errors": "replace",
        "timeout": 1.5,
        "check": False,
    }
    if sys.platform == "win32":
        run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    for cmd, parser in cmds:
        try:
            proc = subprocess.run(cmd, **run_kwargs)
            if proc.returncode == 0 and proc.stdout.strip():
                for iface, ip in parser(proc.stdout):
                    _consider(ip, iface)
                break
        except (OSError, subprocess.SubprocessError):
            continue

    if not seen:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("8.8.8.8", 80))
                _consider(s.getsockname()[0], "")
        except OSError:
            pass

    ordered = sorted(
        seen.values(),
        key=lambda item: (item[0], item[1]["interface"], item[1]["ip"]),
    )
    return [entry for _, entry in ordered]


def discover_remote_hosts() -> list[str]:
    """探测本机可用于手机远程访问的局域网与 Tailscale IPv4 地址列表（Tailscale 优先）。"""
    return [ep["ip"] for ep in discover_remote_endpoints()]


def load_or_create_remote_token(
    token_file: Optional[Path] = DEFAULT_REMOTE_TOKEN_FILE,
) -> str:
    """读取或首次生成持久化的固定远程配对令牌（GUI 与 TUI 共用）。"""
    if token_file is not None:
        try:
            if token_file.is_file():
                existing = token_file.read_text(encoding="utf-8").strip()
                if len(existing) >= 8:
                    return existing
        except OSError:
            pass
    new_token = secrets.token_urlsafe(12)
    if token_file is not None:
        try:
            token_file.parent.mkdir(parents=True, exist_ok=True)
            token_file.write_text(new_token + "\n", encoding="utf-8")
        except OSError as exc:
            logger.debug("持久化远程令牌失败: %s", exc)
    return new_token


def reset_remote_token(
    token_file: Optional[Path] = DEFAULT_REMOTE_TOKEN_FILE,
) -> str:
    """生成并持久化新的远程配对令牌（立即作废旧令牌）。"""
    new_token = secrets.token_urlsafe(12)
    if token_file is not None:
        try:
            token_file.parent.mkdir(parents=True, exist_ok=True)
            token_file.write_text(new_token + "\n", encoding="utf-8")
        except OSError as exc:
            logger.debug("保存新远程令牌失败: %s", exc)
    return new_token


class GuiHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        service: Any,
        *,
        token: str,
        remote_enabled: bool,
        require_auth_on_localhost: bool = False,
        token_file: Optional[Path] = DEFAULT_REMOTE_TOKEN_FILE,
        tunnel_manager: Optional[CloudflareTunnelManager] = None,
    ) -> None:
        self.service = service
        self.auth_token = token
        self.remote_enabled = remote_enabled
        self.require_auth_on_localhost = require_auth_on_localhost
        self.token_file = token_file
        self.tunnel_manager = tunnel_manager or CloudflareTunnelManager()
        super().__init__(server_address, _GuiRequestHandler)

    def rotate_token(self) -> str:
        """重置当前服务的远程访问令牌并持久化。"""
        self.auth_token = reset_remote_token(self.token_file)
        return self.auth_token

    def handle_error(self, request, client_address) -> None:  # type: ignore[override]
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)

    def server_close(self) -> None:
        try:
            if getattr(self, "tunnel_manager", None) is not None:
                self.tunnel_manager.stop()
        finally:
            super().server_close()


def build_pairing_payload(
    *,
    port: int,
    token: str,
    remote_enabled: bool,
    tunnel: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    endpoints = discover_remote_endpoints() if remote_enabled else []
    enriched = [
        {
            **ep,
            "url": _build_url(ep["ip"], port, token=token),
        }
        for ep in endpoints
    ]
    tunnel_info = dict(tunnel) if tunnel is not None else {
        "installed": False,
        "binary_path": "",
        "status": "stopped",
        "running": False,
        "public_url": "",
        "url": "",
        "error": "",
    }
    if tunnel_info.get("running") and tunnel_info.get("url"):
        enriched.insert(
            0,
            {
                "ip": "",
                "interface": "cloudflared",
                "kind": "cloudflare",
                "label": "Cloudflare 公网",
                "url": str(tunnel_info["url"]),
            },
        )
    return {
        "remote_enabled": remote_enabled,
        "local_url": _build_url("127.0.0.1", port),
        "remote_urls": [ep["url"] for ep in enriched],
        "remote_endpoints": enriched,
        "token": token,
        "tunnel": tunnel_info,
    }


_PROXY_FORWARD_HEADERS = (
    "CF-Connecting-IP",
    "CF-Ray",
    "X-Forwarded-For",
    "Forwarded",
)
_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


class _GuiRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: GuiHTTPServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        logger.debug("[gui-http] %s - " + format, self.address_string(), *args)

    def _is_loopback(self) -> bool:
        if self.client_address[0] not in _LOOPBACK_ADDRS:
            return False
        # 通过 Cloudflare Tunnel / 反向代理转发到本机回环的公网请求，必须走令牌鉴权
        for hdr in _PROXY_FORWARD_HEADERS:
            if self.headers.get(hdr):
                return False
        host_hdr = (self.headers.get("Host") or "").strip().lower()
        if host_hdr:
            if host_hdr.startswith("["):
                host_only = host_hdr.split("]", 1)[0] + "]"
            else:
                host_only = host_hdr.split(":", 1)[0]
            if host_only not in _LOCAL_HOSTS:
                return False
        return True

    def _current_tunnel_status(self) -> dict[str, Any]:
        tm = getattr(self.server, "tunnel_manager", None)
        if tm is None:
            return CloudflareTunnelManager().status_dict(token=self.server.auth_token)
        return tm.status_dict(token=self.server.auth_token)

    def _extract_token(self, query: dict[str, list[str]]) -> str:
        auth = self.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        header_tok = self.headers.get("X-Auth-Token", "").strip()
        if header_tok:
            return header_tok
        q_tok = query.get("token", [])
        if q_tok:
            return str(q_tok[0]).strip()
        return ""

    def _check_auth(self, query: dict[str, list[str]]) -> bool:
        if self._is_loopback() and not self.server.require_auth_on_localhost:
            return True
        provided = self._extract_token(query)
        if not provided:
            return False
        return hmac.compare_digest(provided, self.server.auth_token)

    def _send_json(
        self,
        payload: Any,
        status: int = HTTPStatus.OK,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, status: int, message: str) -> None:
        self._send_json({"error": message}, status=status)

    def _read_json_body(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return {}
        try:
            length = int(raw_len)
        except ValueError:
            raise ValueError("Invalid Content-Length")
        if length <= 0:
            return {}
        if length > 2 * 1024 * 1024:
            raise ValueError("Request body too large")
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data

    def _serve_static(self, rel_path: str) -> None:
        clean = rel_path.lstrip("/") or "index.html"
        target = (STATIC_DIR / clean).resolve()
        try:
            target.relative_to(STATIC_DIR.resolve())
        except ValueError:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Forbidden")
            return
        if not target.is_file():
            self._send_error_json(HTTPStatus.NOT_FOUND, "Not found")
            return
        mime, _ = mimetypes.guess_type(str(target))
        if target.suffix == ".webmanifest":
            mime = "application/manifest+json"
        if target.suffix == ".svg":
            mime = "image/svg+xml"
        content_type = mime or "application/octet-stream"
        if content_type.startswith(("text/", "application/javascript", "application/json")):
            content_type += "; charset=utf-8"
        data = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _handle_sse(self) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        sub = self.server.service.subscribe()
        try:
            init_payload = json.dumps(
                self.server.service.get_state(), ensure_ascii=False
            )
            self.wfile.write(f"event: state\ndata: {init_payload}\n\n".encode("utf-8"))
            self.wfile.flush()

            while True:
                try:
                    msg = sub.get(timeout=15.0)
                    ev = msg["event"]
                    data = json.dumps(msg["data"], ensure_ascii=False)
                    frame = f"event: {ev}\ndata: {data}\n\n".encode("utf-8")
                except queue.Empty:
                    frame = b": ping\n\n"
                self.wfile.write(frame)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.server.service.unsubscribe(sub)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if not path.startswith("/api/"):
            self._serve_static(path)
            return

        if path == "/api/health":
            self._send_json({"ok": True})
            return

        if not self._check_auth(query):
            self._send_error_json(HTTPStatus.UNAUTHORIZED, "需要有效的远程配对令牌")
            return

        svc = self.server.service
        if path == "/api/events":
            self._handle_sse()
            return
        if path == "/api/state":
            self._send_json(svc.get_state())
            return
        if path == "/api/meta":
            self._send_json(svc.get_meta())
            return
        if path == "/api/logs":
            limit = int(query.get("limit", ["200"])[0])
            min_level = int(query.get("min_level", ["20"])[0])
            self._send_json({"logs": svc.get_logs(min_level=min_level, limit=limit)})
            return
        if path == "/api/pairing":
            self._send_json(
                build_pairing_payload(
                    port=self.server.server_address[1],
                    token=self.server.auth_token,
                    remote_enabled=self.server.remote_enabled,
                    tunnel=self._current_tunnel_status(),
                )
            )
            return
        if path == "/api/scripts":
            self._send_json(
                {
                    "scripts": svc.list_scripts(),
                    "default_template": svc.get_default_template(),
                }
            )
            return
        if path.startswith("/api/scripts/"):
            name = unquote(path[len("/api/scripts/") :])
            item = svc.get_script(name)
            if item is None:
                self._send_error_json(HTTPStatus.NOT_FOUND, f"未找到脚本: {name}")
            else:
                self._send_json(item)
            return

        self._send_error_json(HTTPStatus.NOT_FOUND, f"Unknown endpoint: {path}")

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if not self._check_auth(query):
            self._send_error_json(HTTPStatus.UNAUTHORIZED, "需要有效的远程配对令牌")
            return

        svc = self.server.service
        try:
            body = self._read_json_body()
            if path == "/api/pairing/reset":
                new_token = (
                    self.server.rotate_token()
                    if hasattr(self.server, "rotate_token")
                    else reset_remote_token(getattr(self.server, "token_file", None))
                )
                self.server.auth_token = new_token
                self._send_json(
                    build_pairing_payload(
                        port=self.server.server_address[1],
                        token=new_token,
                        remote_enabled=self.server.remote_enabled,
                        tunnel=self._current_tunnel_status(),
                    )
                )
                return
            if path == "/api/tunnel/start":
                tm = getattr(self.server, "tunnel_manager", None)
                if tm is None:
                    tm = CloudflareTunnelManager()
                    self.server.tunnel_manager = tm
                wait_sec = float(body.get("wait_seconds", 0.5))
                tm.start(
                    self.server.server_address[1],
                    wait_seconds=max(0.0, min(wait_sec, 15.0)),
                )
                self._send_json(
                    build_pairing_payload(
                        port=self.server.server_address[1],
                        token=self.server.auth_token,
                        remote_enabled=self.server.remote_enabled,
                        tunnel=tm.status_dict(token=self.server.auth_token),
                    )
                )
                return
            if path == "/api/tunnel/stop":
                tm = getattr(self.server, "tunnel_manager", None)
                if tm is not None:
                    tm.stop()
                self._send_json(
                    build_pairing_payload(
                        port=self.server.server_address[1],
                        token=self.server.auth_token,
                        remote_enabled=self.server.remote_enabled,
                        tunnel=self._current_tunnel_status(),
                    )
                )
                return
            if path == "/api/control/start":
                self._send_json(svc.start())
                return
            if path == "/api/control/pause":
                self._send_json(svc.pause())
                return
            if path == "/api/control/resume":
                self._send_json(svc.resume())
                return
            if path == "/api/control/stop":
                self._send_json(svc.stop())
                return
            if path == "/api/queue/tasks":
                self._send_json(svc.add_task(body), status=HTTPStatus.CREATED)
                return
            if path == "/api/queue/move":
                self._send_json(
                    svc.move_task(int(body["index"]), int(body["delta"]))
                )
                return
            if path == "/api/scripts/validate":
                self._send_json(svc.validate_dsl(str(body.get("code", ""))))
                return
            if path == "/api/scripts/complete":
                self._send_json(
                    svc.complete_dsl(
                        str(body.get("code", "")),
                        int(body.get("row", 0)),
                        int(body.get("col", 0)),
                        explicit=bool(body.get("explicit", True)),
                    )
                )
                return
            if path == "/api/scripts/translate":
                raw_answers = body.get("answers")
                answers = raw_answers if isinstance(raw_answers, dict) else None
                self._send_json(
                    svc.translate_nl(
                        str(body.get("text", "")),
                        answers=answers,
                        output_style=str(body.get("output_style", "en")),
                    )
                )
                return
            if path.startswith("/api/scripts/") and path.endswith("/rename"):
                old_name = unquote(path[len("/api/scripts/") : -len("/rename")])
                renamed = svc.rename_script(old_name, str(body.get("new_name", "")))
                self._send_json(renamed)
                return
        except (ValueError, KeyError, json.JSONDecodeError) as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
            return
        except Exception as exc:
            logger.exception("POST %s 处理失败", path)
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))
            return

        self._send_error_json(HTTPStatus.NOT_FOUND, f"Unknown endpoint: {path}")

    def do_PUT(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if not self._check_auth(query):
            self._send_error_json(HTTPStatus.UNAUTHORIZED, "需要有效的远程配对令牌")
            return

        svc = self.server.service
        try:
            body = self._read_json_body()
            if path == "/api/schedule":
                profile = str(body.get("profile", "auto"))
                self._send_json(svc.set_schedule_profile(profile))
                return
            if path == "/api/queue/options":
                self._send_json(
                    svc.set_return_to_courtyard(bool(body.get("return_to_courtyard", True)))
                )
                return
            if path.startswith("/api/queue/tasks/"):
                idx = int(path[len("/api/queue/tasks/") :])
                self._send_json(svc.update_task(idx, body))
                return
            if path.startswith("/api/scripts/"):
                name = unquote(path[len("/api/scripts/") :])
                saved = svc.save_script(
                    name,
                    str(body.get("code", "")),
                    description=str(body.get("description", "")),
                )
                self._send_json(saved)
                return
        except Exception as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
            return

        self._send_error_json(HTTPStatus.NOT_FOUND, f"Unknown endpoint: {path}")

    def do_DELETE(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if not self._check_auth(query):
            self._send_error_json(HTTPStatus.UNAUTHORIZED, "需要有效的远程配对令牌")
            return

        svc = self.server.service
        try:
            if path == "/api/logs":
                self._send_json(svc.clear_logs())
                return
            if path == "/api/queue":
                self._send_json(svc.clear_queue())
                return
            if path.startswith("/api/queue/tasks/"):
                idx = int(path[len("/api/queue/tasks/") :])
                self._send_json(svc.delete_task(idx))
                return
            if path.startswith("/api/scripts/"):
                name = unquote(path[len("/api/scripts/") :])
                ok = svc.delete_script(name)
                if not ok:
                    self._send_error_json(HTTPStatus.NOT_FOUND, f"无法删除脚本: {name}")
                    return
                self._send_json({"deleted": True, "name": name})
                return
        except (ValueError, KeyError) as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
            return

        self._send_error_json(HTTPStatus.NOT_FOUND, f"Unknown endpoint: {path}")


def create_gui_server(
    service: Any,
    *,
    host: str = "127.0.0.1",
    port: int = 17890,
    token: Optional[str] = None,
    token_file: Optional[Path] = DEFAULT_REMOTE_TOKEN_FILE,
    require_auth_on_localhost: bool = False,
) -> tuple[GuiHTTPServer, str, list[str], str]:
    """创建并返回 GUI HTTP/SSE 服务器实例、本机地址、远程配对地址列表与访问令牌。"""
    resolved_token = (token or "").strip() or load_or_create_remote_token(token_file)
    remote_enabled = host in ("0.0.0.0", "::", "")
    server = GuiHTTPServer(
        (host, port),
        service,
        token=resolved_token,
        remote_enabled=remote_enabled,
        require_auth_on_localhost=require_auth_on_localhost,
        token_file=token_file,
    )
    actual_port = server.server_address[1]
    local_url = _build_url("127.0.0.1", actual_port)
    remote_urls = (
        [_build_url(ip, actual_port, token=resolved_token) for ip in discover_remote_hosts()]
        if remote_enabled
        else []
    )
    return server, local_url, remote_urls, resolved_token
