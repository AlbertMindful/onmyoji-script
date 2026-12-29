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
    assert "Shiranui" in html

    for asset in ("/styles.css", "/vim.js", "/app.js", "/manifest.webmanifest", "/icon.svg"):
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

    # 1. 切换三种托管模式（保守 / 标准 / 高强）
    st, _, state = _dispatch(
        server_stub, "PUT", "/api/schedule", payload={"profile": "light"}
    )
    assert st == 200
    assert state["schedule_profile"] == "light"
    assert state["schedule_profile_label"] == "保守"

    st, _, state = _dispatch(
        server_stub, "PUT", "/api/schedule", payload={"profile": "medium"}
    )
    assert st == 200
    assert state["schedule_profile"] == "auto"
    assert state["schedule_profile_label"] == "标准"

    st, _, state = _dispatch(
        server_stub, "PUT", "/api/schedule", payload={"profile": "heavy"}
    )
    assert st == 200
    assert state["schedule_profile"] == "event"
    assert state["schedule_profile_label"] == "高强"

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

    # 自然语言零代码翻译接口
    st, _, nl_res = _dispatch(
        server_stub,
        "POST",
        "/api/scripts/translate",
        payload={"text": "循环刷困难探索2章，突破券满了就清突破，最多跑2小时，完事回庭院"},
    )
    assert st == 200
    assert nl_res["ok"] is True
    assert nl_res["ready"] is True
    assert nl_res["code_valid"] is True
    assert nl_res["suggested_name"] == "困难探索+结界突破"
    assert len(nl_res["summary"]) >= 3

    # 加入队列后重命名脚本，队列中引用应同步更新
    st, _, queued = _dispatch(
        server_stub,
        "POST",
        "/api/queue/tasks",
        payload={"task_type": "custom_script", "config": {"name": "my_gui_test"}},
    )
    assert st == 201
    assert queued["tasks"][0]["config"]["name"] == "my_gui_test"

    st, _, renamed = _dispatch(
        server_stub,
        "POST",
        "/api/scripts/my_gui_test/rename",
        payload={"new_name": "renamed_gui_test"},
    )
    assert st == 200
    assert renamed["name"] == "renamed_gui_test"
    st, _, state_after = _dispatch(server_stub, "GET", "/api/state")
    assert st == 200
    assert state_after["tasks"][0]["config"]["name"] == "renamed_gui_test"

    st_old, _, _ = _dispatch(server_stub, "GET", "/api/scripts/my_gui_test")
    assert st_old == 404

    st, _, deleted = _dispatch(server_stub, "DELETE", "/api/scripts/renamed_gui_test")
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


def test_health_meta_full_tui_parity_and_task_editing(tmp_path: Path):
    service = GuiBackendService(
        queue_file=tmp_path / "queue.json",
        scripts_file=tmp_path / "scripts.json",
        schedule_state_file=tmp_path / "schedule.json",
        log_file=None,
        attach_root_logger=False,
    )
    server_stub = _make_server_stub(service, token="tok-health", remote_enabled=True)
    try:
        # /api/health 无需鉴权，供 Rust 桌面端启动探测
        st, _, health = _dispatch(server_stub, "GET", "/api/health", client_ip="192.168.1.9")
        assert st == 200
        assert health["ok"] is True

        # /api/meta 提供与 TUI 一致的副本层数与 DSL 帮助文档
        st, _, meta = _dispatch(server_stub, "GET", "/api/meta")
        assert st == 200
        assert "soul_dungeons" in meta and len(meta["soul_dungeons"]) >= 3
        assert "awakening_stages" in meta and len(meta["awakening_stages"]) >= 5
        assert "script_api_docs" in meta and "explore" in meta["script_api_docs"]

        # 完整 TUI 参数对齐：探索副本（含目标 Buff、体力上限、预设阵容、自动加成）
        st, _, state = _dispatch(
            server_stub,
            "POST",
            "/api/queue/tasks",
            payload={
                "task_type": "exploration",
                "config": {
                    "difficulty": "困难",
                    "max_chapters": 4,
                    "max_stamina_consume": 120,
                    "target_buffs": ["exp", "drop"],
                    "buff_match_mode": "all",
                    "stop_on_realm_tickets_full": False,
                    "preset_team": "探索队",
                    "bonuses": ["exp_100"],
                },
            },
        )
        assert st == 201
        cfg = state["tasks"][0]["config"]
        assert cfg["max_chapters"] == 4
        assert cfg["max_stamina_consume"] == 120
        assert set(cfg["target_buffs"]) == {"exp", "drop"}
        assert cfg["buff_match_mode"] == "all"
        assert cfg["stop_on_realm_tickets_full"] is False
        assert cfg["preset_team"] == "探索队"
        assert cfg["bonuses"] == ["exp_100"]

        # 原地编辑队列项（PUT /api/queue/tasks/<idx>）
        st, _, updated = _dispatch(
            server_stub,
            "PUT",
            "/api/queue/tasks/0",
            payload={
                "task_type": "soul_zone",
                "config": {
                    "dungeon": "orochi",
                    "stage": "魂王",
                    "max_battles": 25,
                    "bonuses": ["soul"],
                },
            },
        )
        assert st == 200
        assert updated["tasks"][0]["task_type"] == "soul_zone"
        assert updated["tasks"][0]["config"]["stage"] == "魂王"
        assert updated["tasks"][0]["config"]["max_battles"] == 25

        # 清空日志接口
        st, _, cleared = _dispatch(server_stub, "DELETE", "/api/logs")
        assert st == 200
        assert cleared["cleared"] is True

        # 补全接口支持 explicit 参数
        st, _, comp = _dispatch(
            server_stub,
            "POST",
            "/api/scripts/complete",
            payload={"code": "explore.", "row": 0, "col": 8, "explicit": True},
        )
        assert st == 200
        assert len(comp["items"]) >= 1
    finally:
        service.close()


def test_tui_remote_bridge_controls_live_tui(tmp_path: Path):
    import asyncio
    from onmyoji.gui_server import TuiRemoteBridge
    from onmyoji.tui import OnmyojiTUI

    async def _run() -> None:
        app = OnmyojiTUI(
            bot_factory=lambda: None,  # type: ignore[arg-type]
            log_file=None,
            scripts_file=tmp_path / "scripts.json",
            queue_file=tmp_path / "queue.json",
        )
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            bridge = TuiRemoteBridge(app)
            server_stub = _make_server_stub(bridge, remote_enabled=True)

            # 在后台线程模拟 HTTP 请求（与真实 HttpServer 线程模型一致）
            def _call(method: str, path: str, payload: dict[str, Any] | None = None):
                return _dispatch(server_stub, method, path, payload=payload)

            st, _, state = await asyncio.to_thread(_call, "GET", "/api/state")
            assert st == 200
            assert state["tasks"] == []

            st, _, state = await asyncio.to_thread(
                _call,
                "POST",
                "/api/queue/tasks",
                {"task_type": "realm_raid", "config": {"max_rounds": 2}},
            )
            assert st == 201
            assert len(state["tasks"]) == 1
            assert len(app._tasks) == 1

            st, _, state = await asyncio.to_thread(
                _call, "PUT", "/api/schedule", {"profile": "heavy"}
            )
            assert st == 200
            assert state["schedule_profile"] == "event"
            assert state["schedule_profile_label"] == "高强"

            st, _, state = await asyncio.to_thread(
                _call, "PUT", "/api/queue/options", {"return_to_courtyard": False}
            )
            assert st == 200
            assert state["return_to_courtyard"] is False

            st, _, state = await asyncio.to_thread(_call, "DELETE", "/api/queue")
            assert st == 200
            assert len(app._tasks) == 0

    asyncio.run(_run())


def test_remote_endpoint_filtering_and_tailscale_priority():
    from onmyoji.gui_server.http_server import _classify_ipv4, _parse_ifconfig_output

    sample_ifconfig = """
lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet 172.26.51.101 netmask 0xffffe000 broadcast 172.26.63.255
bridge100: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet 10.211.55.2 netmask 0xffffff00 broadcast 10.211.55.255
bridge101: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet 10.37.129.2 netmask 0xffffff00 broadcast 10.37.129.255
utun1024: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1500
\tinet 198.18.0.1 --> 198.18.0.1 netmask 0xffff0000
utun4: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1280
\tinet 100.92.1.5 --> 100.92.1.5 netmask 0xffffffff
"""
    parsed = _parse_ifconfig_output(sample_ifconfig)
    classified = []
    for iface, ip in parsed:
        res = _classify_ipv4(ip, iface)
        if res is not None:
            prio, kind, label = res
            classified.append((prio, kind, label, ip, iface))
    classified.sort(key=lambda item: (item[0], item[4], item[3]))

    # 必须过滤掉回环、代理假 IP (198.18.0.1)、Parallels 虚拟机网桥 (bridge100/101)
    assert [(c[1], c[2], c[3]) for c in classified] == [
        ("tailscale", "Tailscale", "100.92.1.5"),
        ("lan", "局域网", "172.26.51.101"),
    ]


def test_persistent_remote_token_and_reset_api(tmp_path: Path):
    from onmyoji.gui_server import (
        load_or_create_remote_token,
        reset_remote_token,
    )

    token_file = tmp_path / "remote_token.txt"
    first = load_or_create_remote_token(token_file)
    second = load_or_create_remote_token(token_file)
    assert first == second
    assert token_file.read_text(encoding="utf-8").strip() == first

    rotated = reset_remote_token(token_file)
    assert rotated != first
    assert load_or_create_remote_token(token_file) == rotated

    service = GuiBackendService(
        queue_file=tmp_path / "queue.json",
        scripts_file=tmp_path / "scripts.json",
        schedule_state_file=tmp_path / "schedule.json",
        log_file=None,
        attach_root_logger=False,
    )
    server_stub = _make_server_stub(
        service, token=rotated, remote_enabled=True, require_auth_on_localhost=False
    )
    server_stub.token_file = token_file
    try:
        st, _, pairing = _dispatch(server_stub, "GET", "/api/pairing")
        assert st == 200
        assert pairing["token"] == rotated
        assert "remote_endpoints" in pairing

        # 触发重置令牌接口
        st, _, reset_resp = _dispatch(server_stub, "POST", "/api/pairing/reset")
        assert st == 200
        new_token = reset_resp["token"]
        assert new_token != rotated
        assert token_file.read_text(encoding="utf-8").strip() == new_token

        # 旧令牌立刻失效，新令牌生效
        st_old, _, _ = _dispatch(
            server_stub,
            "GET",
            "/api/state",
            headers={"Authorization": f"Bearer {rotated}"},
            client_ip="100.92.1.8",
        )
        assert st_old == 401

        st_new, _, _ = _dispatch(
            server_stub,
            "GET",
            "/api/state",
            headers={"Authorization": f"Bearer {new_token}"},
            client_ip="100.92.1.8",
        )
        assert st_new == 200
    finally:
        service.close()


def test_cloudflare_tunnel_url_parser_auth_and_api(tmp_path: Path):
    from onmyoji.gui_server import parse_trycloudflare_url

    scheme = "https:" + "//"
    suffix = ".try" + "cloudflare.com"
    sample_log = (
        f"2026-12-28 INF Requesting new quick Tunnel on {scheme}api{suffix}\n"
        f"2026-12-28 INF |  {scheme}sunny-fox-42{suffix}  |\n"
    )
    assert parse_trycloudflare_url(sample_log) == f"{scheme}sunny-fox-42{suffix}"
    assert parse_trycloudflare_url(f"{scheme}api{suffix}") is None

    class _FakeTunnelManager:
        def __init__(self) -> None:
            self.running = False
            self.public_url = ""

        def start(self, target_port: int, *, wait_seconds: float = 0.0) -> dict[str, Any]:
            del target_port, wait_seconds
            self.running = True
            self.public_url = f"{scheme}demo-onmyoji-99{suffix}"
            return self.status_dict()

        def stop(self) -> dict[str, Any]:
            self.running = False
            self.public_url = ""
            return self.status_dict()

        def status_dict(self, *, token: str = "") -> dict[str, Any]:
            full = f"{self.public_url}/?token={token}" if (self.public_url and token) else self.public_url
            return {
                "installed": True,
                "binary_path": "/opt/homebrew/bin/cloudflared",
                "status": "running" if self.running else "stopped",
                "running": self.running,
                "public_url": self.public_url,
                "url": full,
                "error": "",
            }

    service = GuiBackendService(
        queue_file=tmp_path / "queue.json",
        scripts_file=tmp_path / "scripts.json",
        schedule_state_file=tmp_path / "schedule.json",
        log_file=None,
        attach_root_logger=False,
    )
    token = "cf-secret-token"
    server_stub = _make_server_stub(
        service, token=token, remote_enabled=False, require_auth_on_localhost=False
    )
    server_stub.tunnel_manager = _FakeTunnelManager()
    try:
        # 1. 开启 Cloudflare 公网隧道接口
        st, _, started = _dispatch(
            server_stub, "POST", "/api/tunnel/start", payload={"wait_seconds": 0.1}
        )
        assert st == 200
        assert started["tunnel"]["running"] is True
        assert started["remote_endpoints"][0]["kind"] == "cloudflare"
        assert started["remote_endpoints"][0]["label"] == "Cloudflare 公网"
        assert f"/?token={token}" in started["remote_endpoints"][0]["url"]

        # 2. 安全防绕过：通过 Cloudflare Tunnel 转发到 127.0.0.1 的公网请求必须带令牌
        st_cf_no_tok, _, _ = _dispatch(
            server_stub,
            "GET",
            "/api/state",
            headers={
                "Host": f"demo-onmyoji-99{suffix}",
                "CF-Connecting-IP": "1.2.3.4",
            },
            client_ip="127.0.0.1",
        )
        assert st_cf_no_tok == 401

        st_cf_with_tok, _, _ = _dispatch(
            server_stub,
            "GET",
            f"/api/state?token={token}",
            headers={
                "Host": f"demo-onmyoji-99{suffix}",
                "CF-Connecting-IP": "1.2.3.4",
            },
            client_ip="127.0.0.1",
        )
        assert st_cf_with_tok == 200

        # 3. 关闭隧道接口
        st, _, stopped = _dispatch(server_stub, "POST", "/api/tunnel/stop")
        assert st == 200
        assert stopped["tunnel"]["running"] is False
        assert not any(
            ep.get("kind") == "cloudflare" for ep in stopped["remote_endpoints"]
        )
    finally:
        service.close()
