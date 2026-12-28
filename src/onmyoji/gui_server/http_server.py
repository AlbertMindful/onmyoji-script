"""零依赖多线程 HTTP + SSE 服务端（支持本地桌面 GUI 与局域网/Tailscale 手机远程遥控）。"""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import mimetypes
from pathlib import Path
import queue
import secrets
import socket
import subprocess
from typing import Any, Optional
from urllib.parse import parse_qs, unquote, urlparse

from onmyoji.logger import get_logger

logger = get_logger("gui_server.http")

STATIC_DIR = Path(__file__).resolve().parent / "static"
_LOOPBACK_ADDRS = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1"})


def _build_url(host: str, port: int, *, token: Optional[str] = None) -> str:
    base = f"http:{'//'}{host}:{port}"
    if token:
        return f"{base}/?token={token}"
    return base


def discover_remote_hosts() -> list[str]:
    """探测本机可用于手机远程访问的局域网与 Tailscale IPv4 地址。"""
    found: list[str] = []

    def _add(ip: str) -> None:
        ip = ip.strip()
        if not ip or ip.startswith("127.") or ip.startswith("169.254."):
            return
        if ip not in found:
            found.append(ip)

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            _add(s.getsockname()[0])
    except OSError:
        pass

    for cmd in (["ifconfig"], ["ip", "-4", "addr"]):
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if proc.returncode == 0:
                for token in proc.stdout.split():
                    parts = token.split("/")[0].split(".")
                    if len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
                        ip = ".".join(parts)
                        if not ip.endswith(".255") and not ip.startswith("255."):
                            _add(ip)
                break
        except (OSError, subprocess.SubprocessError):
            continue

    return found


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
    ) -> None:
        self.service = service
        self.auth_token = token
        self.remote_enabled = remote_enabled
        self.require_auth_on_localhost = require_auth_on_localhost
        super().__init__(server_address, _GuiRequestHandler)


class _GuiRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: GuiHTTPServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        logger.debug("[gui-http] %s - " + format, self.address_string(), *args)

    def _is_loopback(self) -> bool:
        return self.client_address[0] in _LOOPBACK_ADDRS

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
            port = self.server.server_address[1]
            hosts = discover_remote_hosts() if self.server.remote_enabled else []
            token = self.server.auth_token
            self._send_json(
                {
                    "remote_enabled": self.server.remote_enabled,
                    "local_url": _build_url("127.0.0.1", port),
                    "remote_urls": [
                        _build_url(h, port, token=token) for h in hosts
                    ],
                    "token": token,
                }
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
    require_auth_on_localhost: bool = False,
) -> tuple[GuiHTTPServer, str, list[str], str]:
    """创建并返回 GUI HTTP/SSE 服务器实例、本机地址、远程配对地址列表与访问令牌。"""
    resolved_token = (token or "").strip() or secrets.token_urlsafe(12)
    remote_enabled = host in ("0.0.0.0", "::", "")
    server = GuiHTTPServer(
        (host, port),
        service,
        token=resolved_token,
        remote_enabled=remote_enabled,
        require_auth_on_localhost=require_auth_on_localhost,
    )
    actual_port = server.server_address[1]
    local_url = _build_url("127.0.0.1", actual_port)
    remote_urls = (
        [_build_url(ip, actual_port, token=resolved_token) for ip in discover_remote_hosts()]
        if remote_enabled
        else []
    )
    return server, local_url, remote_urls, resolved_token
