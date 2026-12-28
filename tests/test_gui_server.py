"""GUI HTTP/SSE 服务端与业务层离线单元测试（进程内无端口直调，兼容离线沙箱）。"""

from __future__ import annotations

import io
import json
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any

import pytest

from onmyoji.gui_server import GuiBackendService
from onmyoji.gui_server.http_server import _GuiRequestHandler


class _FakeSocket:
    def __init__(self, raw_request: bytes) -> None:
        self._rfile = io.BytesIO(raw_request)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *_args: Any, **_kwargs: Any) -> io.BytesIO:
        if "r" in mode:
            return self._rfile
        return self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    def get_response_bytes(self) -> bytes:
        return self._wfile.getvalue()


def _dispatch(
    server_stub: Any,
    method: str,
    path: str,
    *,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    client_ip: str = "127.0.0.1",
) -> tuple[int, dict[str, str], Any]:
    body = b""
    req_headers = {"Host": "127.0.0.1:17890"}
    if headers:
        req_headers.update(headers)
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
        req_headers["Content-Length"] = str(len(body))

    lines = [f"{method} {path} HTTP/1.1"]
    for k, v in req_headers.items():
        lines.append(f"{k}: {v}")
    raw_req = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + body

    sock = _FakeSocket(raw_req)
    _GuiRequestHandler(sock, (client_ip, 54321), server_stub)
    raw_resp = sock.get_response_bytes()
    head, _, resp_body = raw_resp.partition(b"\r\n\r\n")
    head_lines = head.decode("utf-8", errors="replace").split("\r\n")
    status_code = int(head_lines[0].split(" ", 2)[1])
    resp_headers: dict[str, str] = {}
    for line in head_lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            resp_headers[k.strip().lower()] = v.strip()

    ct = resp_headers.get("content-type", "")
    text = resp_body.decode("utf-8", errors="replace")
    if "application/json" in ct:
        return status_code, resp_headers, json.loads(text)
    return status_code, resp_headers, text


def _make_server_stub(
    service: GuiBackendService,
    *,
    token: str = "test-secret-token",
    remote_enabled: bool = False,
    require_auth_on_localhost: bool = False,
) -> Any:
    return SimpleNamespace(
        service=service,
        auth_token=token,
        remote_enabled=remote_enabled,
        require_auth_on_localhost=require_auth_on_localhost,
        server_address=("127.0.0.1", 17890),
    )


@pytest.fixture()
def gui_env(tmp_path: Path):
    service = GuiBackendService(
        queue_file=tmp_path / "queue.json",
        scripts_file=tmp_path / "scripts.json",
        schedule_state_file=tmp_path / "schedule.json",
        log_file=None,
        attach_root_logger=False,
    )
    server_stub = _make_server_stub(service)
    try:
        yield server_stub, service
    finally:
        service.close()


def test_static_assets_served(gui_env):
    server_stub, _service = gui_env
    status, headers, html = _dispatch(server_stub, "GET", "/")
    assert status == 200
    assert "text/html" in headers["content-type"]
    assert "阴阳师" in html

    for asset in ("/styles.css", "/app.js", "/manifest.webmanifest", "/icon.svg"):
        st, _hdrs, body = _dispatch(server_stub, "GET", asset)
        assert st == 200
        assert len(body) > 20


def test_remote_token_auth_enforced(tmp_path: Path):
    service = GuiBackendService(
        queue_file=tmp_path / "queue.json",
        scripts_file=tmp_path / "scripts.json",
        schedule_state_file=tmp_path / "schedule.json",
        log_file=None,
        attach_root_logger=False,
    )
    token = "remote-tok-123"
    server_stub = _make_server_stub(
        service,
        token=token,
        remote_enabled=True,
        require_auth_on_localhost=False,
    )
    try:
        # 局域网非回环客户端必须携带令牌
        st_unauth, _, _ = _dispatch(
            server_stub, "GET", "/api/state", client_ip="192.168.1.88"
        )
        assert st_unauth == 401

        st_wrong, _, _ = _dispatch(
            server_stub,
            "GET",
            "/api/state",
            headers={"Authorization": "Bearer wrong-token"},
            client_ip="192.168.1.88",
        )
        assert st_wrong == 401

        st_bearer, _, data = _dispatch(
            server_stub,
            "GET",
            "/api/state",
            headers={"Authorization": f"Bearer {token}"},
            client_ip="192.168.1.88",
        )
        assert st_bearer == 200
        assert data["schedule_profile"] == "auto"

        st_query, _, data_q = _dispatch(
            server_stub,
            "GET",
            f"/api/state?token={token}",
            client_ip="100.64.0.12",
        )
        assert st_query == 200
        assert data_q["run_state"] == "idle"
    finally:
        service.close()


def test_schedule_profile_and_queue_crud(gui_env):
    server_stub, _service = gui_env

    # 1. 切换三档托管节奏（轻度 / 中度 / 重度）
    st, _, state = _dispatch(
        server_stub, "PUT", "/api/schedule", payload={"profile": "light"}
    )
    assert st == 200
    assert state["schedule_profile"] == "light"
    assert state["schedule_profile_label"] == "轻度"

    st, _, state = _dispatch(
        server_stub, "PUT", "/api/schedule", payload={"profile": "medium"}
    )
    assert st == 200
    assert state["schedule_profile"] == "auto"
    assert state["schedule_profile_label"] == "中度"

    st, _, state = _dispatch(
        server_stub, "PUT", "/api/schedule", payload={"profile": "heavy"}
    )
    assert st == 200
    assert state["schedule_profile"] == "event"
    assert state["schedule_profile_label"] == "重度"

    # 2. 队列增删改序与选项
    st, _, state = _dispatch(
        server_stub,
        "POST",
        "/api/queue/tasks",
        payload={"task_type": "exploration", "config": {"difficulty": "困难", "max_chapters": 3}},
    )
    assert st == 201
    assert len(state["tasks"]) == 1

    st, _, state = _dispatch(
        server_stub,
        "POST",
        "/api/queue/tasks",
        payload={"task_type": "realm_raid", "config": {"max_rounds": 2}},
    )
    assert st == 201
    assert len(state["tasks"]) == 2
    assert state["tasks"][0]["task_type"] == "exploration"

    st, _, state = _dispatch(
        server_stub,
        "POST",
        "/api/queue/move",
        payload={"index": 1, "delta": -1},
    )
    assert st == 200
    assert state["tasks"][0]["task_type"] == "realm_raid"

    st, _, state = _dispatch(
        server_stub,
        "PUT",
        "/api/queue/options",
        payload={"return_to_courtyard": False},
    )
    assert st == 200
    assert state["return_to_courtyard"] is False

    st, _, state = _dispatch(server_stub, "DELETE", "/api/queue/tasks/0")
    assert st == 200
    assert len(state["tasks"]) == 1

    st, _, state = _dispatch(server_stub, "DELETE", "/api/queue")
    assert st == 200
    assert state["tasks"] == []


def test_scripts_crud_and_dsl_validation(gui_env):
    server_stub, _service = gui_env

    # 仅展示用户自定义脚本，不暴露底层内置 DSL 源码
    st, _, listing = _dispatch(server_stub, "GET", "/api/scripts")
    assert st == 200
    assert listing["scripts"] == []
    assert "default_template" in listing

    st_builtin, _, _ = _dispatch(server_stub, "GET", "/api/scripts/explore")
    assert st_builtin == 404

    code = "schedule light\nwait 0.1s\n"
    st, _, val_ok = _dispatch(
        server_stub, "POST", "/api/scripts/validate", payload={"code": code}
    )
    assert st == 200
    assert val_ok["ok"] is True

    st, _, val_bad = _dispatch(
        server_stub,
        "POST",
        "/api/scripts/validate",
        payload={"code": "this_is_not_valid_syntax ???"},
    )
    assert st == 200
    assert val_bad["ok"] is False
    assert val_bad["error"]

    st, _, saved = _dispatch(
        server_stub,
        "PUT",
        "/api/scripts/my_gui_test",
        payload={"code": code, "description": "GUI test script"},
    )
    assert st == 200
    assert saved["name"] == "my_gui_test"
    assert saved["readonly"] is False

    st, _, fetched = _dispatch(server_stub, "GET", "/api/scripts/my_gui_test")
    assert st == 200
    assert fetched["code"] == code

    st, _, comp = _dispatch(
        server_stub,
        "POST",
        "/api/scripts/complete",
        payload={"code": "sch", "row": 0, "col": 3},
    )
    assert st == 200
    assert "items" in comp

    st, _, deleted = _dispatch(server_stub, "DELETE", "/api/scripts/my_gui_test")
    assert st == 200
    assert deleted["deleted"] is True


def test_sse_pubsub_broadcast(gui_env):
    _server_stub, service = gui_env
    sub = service.subscribe()
    try:
        service.set_schedule_profile("light")
        msg = sub.get(timeout=1.0)
        assert msg["event"] == "state"
        assert msg["data"]["schedule_profile"] == "light"
    finally:
        service.unsubscribe(sub)


def test_start_and_stop_lifecycle_with_fake_bot(tmp_path: Path):
    class _FakeBot:
        def __init__(self) -> None:
            self.stopped = False

        def close(self) -> None:
            self.stopped = True

    service = GuiBackendService(
        queue_file=tmp_path / "queue.json",
        scripts_file=tmp_path / "scripts.json",
        schedule_state_file=tmp_path / "schedule.json",
        log_file=None,
        attach_root_logger=False,
        bot_factory=lambda: _FakeBot(),
    )
    try:
        service.save_script("quick_sleep", "wait(2)\n")
        service.add_task({"task_type": "custom_script", "config": {"name": "quick_sleep"}})

        started = service.start()
        assert started["is_running"] is True

        time.sleep(0.15)
        stopped = service.stop()
        assert stopped["run_state"] in ("stopping", "idle")

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and service.get_state()["is_running"]:
            time.sleep(0.05)

        assert service.get_state()["is_running"] is False
    finally:
        service.close()
