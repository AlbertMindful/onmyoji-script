"""TUI 内置手机远程遥控桥接层（共享实时状态、队列、日志与执行控制）。"""

from __future__ import annotations

from dataclasses import asdict
import logging
import queue
import threading
import time
from typing import Any, Callable, Optional

from onmyoji.dsl import (
    CHINESE_SCRIPT_TEMPLATE,
    DEFAULT_SCRIPT_TEMPLATE,
    ScriptError,
    get_code_hint,
    get_completions,
    validate_script,
)
from onmyoji.dsl_frontend import is_high_level_dsl
from onmyoji.dsl_nl_translator import translate_natural_language
from onmyoji.gui_server.http_server import (
    GuiHTTPServer,
    build_pairing_payload,
    create_gui_server,
)
from onmyoji.gui_server.service import (
    build_task_from_payload,
    build_ui_metadata,
    serialize_task_item,
)
from onmyoji.scheduler import normalize_schedule_profile
from onmyoji.tui.runner import (
    CustomScriptConfig,
    TaskType,
    format_stamina_display,
    format_stamina_eta,
)


def _format_duration(started_at: Optional[float], finished_at: Optional[float]) -> str:
    if started_at is None:
        return "00:00:00"
    end = finished_at if finished_at is not None else time.monotonic()
    total = max(0, int(end - started_at))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def _elapsed_seconds(started_at: Optional[float], finished_at: Optional[float]) -> float:
    if started_at is None:
        return 0.0
    end = finished_at if finished_at is not None else time.monotonic()
    return max(0.0, end - started_at)


class TuiRemoteBridge:
    """将正在运行的 OnmyojiTUI 实时桥接为 GuiHTTPServer 服务对象。"""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._lock = threading.RLock()
        self._subscribers: set[queue.Queue[dict[str, Any]]] = set()
        self._log_seq: int = 0

    def _run_on_ui(self, fn: Callable[[], Any]) -> Any:
        if threading.current_thread() is threading.main_thread():
            return fn()
        return self._app.call_from_thread(fn)

    # ------------------------------------------------------------------
    # SSE 订阅与广播
    # ------------------------------------------------------------------
    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=128)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def _broadcast(self, event_type: str, data: dict[str, Any]) -> None:
        payload = {"event": event_type, "data": data}
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(payload)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except queue.Empty:
                    pass

    def push_state(self) -> None:
        with self._lock:
            if not self._subscribers:
                return
        try:
            snap = self.get_state()
            self._broadcast("state", snap)
        except Exception:
            pass

    def push_log(self, level: int, formatted: str) -> None:
        with self._lock:
            if not self._subscribers:
                return
            self._log_seq += 1
            entry = {
                "id": self._log_seq,
                "level": logging.getLevelName(level),
                "level_no": level,
                "logger": "onmyoji.tui",
                "message": formatted,
                "formatted": formatted,
            }
        self._broadcast("log", entry)

    # ------------------------------------------------------------------
    # 只读状态与元数据
    # ------------------------------------------------------------------
    def get_meta(self) -> dict[str, Any]:
        return build_ui_metadata(log_file=self._app._log_file)

    def _build_state_on_ui(self) -> dict[str, Any]:
        app = self._app
        snap = app._snapshot
        elapsed = _elapsed_seconds(snap.started_at, snap.finished_at)
        eta = format_stamina_eta(
            snap.stamina_consumed,
            elapsed,
            sec_per_stamina=snap.estimated_sec_per_stamina,
            daily_active_hours=snap.schedule_daily_active_hours,
        )
        return {
            "run_state": snap.run_state.name.lower(),
            "run_state_label": snap.run_state.value,
            "is_running": app._is_worker_alive(),
            "is_paused": app._controller.is_paused,
            "current_index": snap.current_index,
            "total_tasks": len(app._tasks),
            "current_task_name": snap.current_task_name,
            "current_scene": snap.current_scene,
            "progress_text": snap.progress_text,
            "last_stop_reason": snap.last_stop_reason,
            "elapsed_display": _format_duration(snap.started_at, snap.finished_at),
            "completed_tasks": snap.completed_tasks,
            "total_battles": snap.total_battles,
            "total_wins": snap.total_wins,
            "total_losses": snap.total_losses,
            "current_stamina": snap.current_stamina,
            "stamina_consumed": snap.stamina_consumed,
            "stamina_display": format_stamina_display(
                snap.current_stamina, snap.stamina_consumed
            ),
            "stamina_eta": eta,
            "realm_tickets": snap.realm_tickets,
            "attention_state": snap.attention_state,
            "schedule_profile": app._schedule_profile.value,
            "schedule_profile_label": app._schedule_profile.label,
            "return_to_courtyard": app._return_to_courtyard,
            "tasks": [
                serialize_task_item(i, t) for i, t in enumerate(app._tasks)
            ],
        }

    def get_state(self) -> dict[str, Any]:
        return self._run_on_ui(self._build_state_on_ui)

    def get_logs(self, *, min_level: int = logging.INFO, limit: int = 200) -> list[dict[str, Any]]:
        def _collect() -> list[dict[str, Any]]:
            items = [
                {
                    "id": idx + 1,
                    "level": logging.getLevelName(lv),
                    "level_no": lv,
                    "logger": "onmyoji.tui",
                    "message": msg,
                    "formatted": msg,
                }
                for idx, (lv, msg) in enumerate(self._app._log_buffer)
                if lv >= min_level
            ]
            return items[-max(1, min(limit, 1000)) :]

        return self._run_on_ui(_collect)

    def clear_logs(self) -> dict[str, Any]:
        def _clear() -> dict[str, Any]:
            self._app._handle_clear_log()
            return {"cleared": True}

        return self._run_on_ui(_clear)

    # ------------------------------------------------------------------
    # 控制与队列操作（直接同步刷新 TUI 界面）
    # ------------------------------------------------------------------
    def set_schedule_profile(self, raw_profile: str) -> dict[str, Any]:
        profile = normalize_schedule_profile(raw_profile)

        def _apply() -> dict[str, Any]:
            self._app._apply_schedule_profile_from_worker(profile)
            return self._build_state_on_ui()

        state = self._run_on_ui(_apply)
        self._broadcast("state", state)
        return state

    def start(self) -> dict[str, Any]:
        def _do() -> dict[str, Any]:
            if not self._app._tasks:
                raise ValueError("执行队列为空，请先添加至少一个任务")
            self._app._start_execution()
            return self._build_state_on_ui()

        state = self._run_on_ui(_do)
        self._broadcast("state", state)
        return state

    def pause(self) -> dict[str, Any]:
        def _do() -> dict[str, Any]:
            if self._app._is_worker_alive() and not self._app._controller.is_paused:
                self._app._toggle_pause_state()
            return self._build_state_on_ui()

        state = self._run_on_ui(_do)
        self._broadcast("state", state)
        return state

    def resume(self) -> dict[str, Any]:
        def _do() -> dict[str, Any]:
            if self._app._is_worker_alive() and self._app._controller.is_paused:
                self._app._toggle_pause_state()
            return self._build_state_on_ui()

        state = self._run_on_ui(_do)
        self._broadcast("state", state)
        return state

    def stop(self) -> dict[str, Any]:
        def _do() -> dict[str, Any]:
            self._app._stop_execution()
            return self._build_state_on_ui()

        state = self._run_on_ui(_do)
        self._broadcast("state", state)
        return state

    def set_return_to_courtyard(self, enabled: bool) -> dict[str, Any]:
        def _do() -> dict[str, Any]:
            from textual.widgets import Checkbox

            self._app._return_to_courtyard = bool(enabled)
            if self._app.is_mounted:
                try:
                    self._app.query_one("#chk-return-courtyard", Checkbox).value = bool(enabled)
                except Exception:
                    pass
            self._app._persist_queue()
            return self._build_state_on_ui()

        state = self._run_on_ui(_do)
        self._broadcast("state", state)
        return state

    def add_task(self, payload: dict[str, Any]) -> dict[str, Any]:
        def _do() -> dict[str, Any]:
            if self._app._is_worker_alive():
                raise ValueError("运行中暂不支持修改队列，请先停止运行")
            task = build_task_from_payload(payload, script_store=self._app._script_store)
            self._app._tasks.append(task)
            self._app._refresh_queue_view(select_index=len(self._app._tasks) - 1)
            self._app._persist_queue()
            return self._build_state_on_ui()

        state = self._run_on_ui(_do)
        self._broadcast("state", state)
        return state

    def update_task(self, index: int, payload: dict[str, Any]) -> dict[str, Any]:
        def _do() -> dict[str, Any]:
            if self._app._is_worker_alive():
                raise ValueError("运行中暂不支持修改队列，请先停止运行")
            if not (0 <= index < len(self._app._tasks)):
                raise ValueError("任务索引越界")
            task = build_task_from_payload(payload, script_store=self._app._script_store)
            self._app._tasks[index] = task
            self._app._refresh_queue_view(select_index=index)
            self._app._persist_queue()
            return self._build_state_on_ui()

        state = self._run_on_ui(_do)
        self._broadcast("state", state)
        return state

    def move_task(self, index: int, delta: int) -> dict[str, Any]:
        def _do() -> dict[str, Any]:
            if self._app._is_worker_alive():
                raise ValueError("运行中暂不支持修改队列，请先停止运行")
            target = index + delta
            if 0 <= index < len(self._app._tasks) and 0 <= target < len(self._app._tasks):
                self._app._tasks[index], self._app._tasks[target] = (
                    self._app._tasks[target],
                    self._app._tasks[index],
                )
                self._app._refresh_queue_view(select_index=target)
                self._app._persist_queue()
            return self._build_state_on_ui()

        state = self._run_on_ui(_do)
        self._broadcast("state", state)
        return state

    def delete_task(self, index: int) -> dict[str, Any]:
        def _do() -> dict[str, Any]:
            if self._app._is_worker_alive():
                raise ValueError("运行中暂不支持修改队列，请先停止运行")
            if not (0 <= index < len(self._app._tasks)):
                raise ValueError("任务索引越界")
            self._app._tasks.pop(index)
            self._app._refresh_queue_view(
                select_index=min(index, len(self._app._tasks) - 1)
            )
            self._app._persist_queue()
            return self._build_state_on_ui()

        state = self._run_on_ui(_do)
        self._broadcast("state", state)
        return state

    def clear_queue(self) -> dict[str, Any]:
        def _do() -> dict[str, Any]:
            if self._app._is_worker_alive():
                raise ValueError("运行中暂不支持修改队列，请先停止运行")
            self._app._tasks.clear()
            self._app._refresh_queue_view()
            self._app._persist_queue()
            return self._build_state_on_ui()

        state = self._run_on_ui(_do)
        self._broadcast("state", state)
        return state

    # ------------------------------------------------------------------
    # 脚本管理与 DSL 检查/补全
    # ------------------------------------------------------------------
    def list_scripts(self) -> list[dict[str, Any]]:
        def _do() -> list[dict[str, Any]]:
            self._app._sync_external_scripts()
            return [
                {"name": s.name, "description": "", "readonly": False, "code": s.code}
                for s in self._app._script_store.list_all()
            ]

        return self._run_on_ui(_do)

    def get_script(self, name: str) -> Optional[dict[str, Any]]:
        def _do() -> Optional[dict[str, Any]]:
            s = self._app._script_store.get(name)
            if s is None:
                return None
            return {"name": s.name, "description": "", "readonly": False, "code": s.code}

        return self._run_on_ui(_do)

    def get_default_template(self) -> str:
        return DEFAULT_SCRIPT_TEMPLATE

    def get_chinese_template(self) -> str:
        return CHINESE_SCRIPT_TEMPLATE

    def save_script(self, name: str, code: str, description: str = "") -> dict[str, Any]:
        del description
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("脚本名称不能为空")
        validate_script(code)

        def _do() -> dict[str, Any]:
            from textual.widgets import Select

            saved = self._app._script_store.save(clean_name, code)
            for t in self._app._tasks:
                if (
                    t.task_type is TaskType.CUSTOM_SCRIPT
                    and isinstance(t.config, CustomScriptConfig)
                    and t.config.name == saved.name
                ):
                    t.config = CustomScriptConfig(name=saved.name, code=saved.code)
            if self._app.is_mounted:
                try:
                    sel = self._app.query_one("#select-task-type", Select)
                    sel.set_options(self._app._build_task_type_options())
                except Exception:
                    pass
                self._app._refresh_queue_view()
            self._app._persist_queue()
            return {
                "name": saved.name,
                "description": "",
                "readonly": False,
                "code": saved.code,
            }

        saved_item = self._run_on_ui(_do)
        self.push_state()
        return saved_item

    def rename_script(self, old_name: str, new_name: str) -> dict[str, Any]:
        old_clean = old_name.strip()
        new_clean = new_name.strip()
        if not old_clean:
            raise ValueError("原脚本名称不能为空")
        if not new_clean:
            raise ValueError("新脚本名称不能为空")

        def _do() -> dict[str, Any]:
            from textual.widgets import Select

            self._app._sync_external_scripts()
            existing = self._app._script_store.get(old_clean)
            if existing is None:
                raise ValueError(f"未找到脚本: {old_clean}")
            if new_clean == existing.name:
                return {
                    "name": existing.name,
                    "old_name": existing.name,
                    "description": "",
                    "readonly": False,
                    "code": existing.code,
                }
            if self._app._script_store.get(new_clean) is not None:
                raise ValueError(f"已存在同名脚本: {new_clean}")
            saved = self._app._script_store.save(new_clean, existing.code)
            self._app._script_store.delete(existing.name)
            for t in self._app._tasks:
                if (
                    t.task_type is TaskType.CUSTOM_SCRIPT
                    and isinstance(t.config, CustomScriptConfig)
                    and t.config.name == existing.name
                ):
                    t.config = CustomScriptConfig(name=saved.name, code=saved.code)
            if self._app.is_mounted:
                try:
                    sel = self._app.query_one("#select-task-type", Select)
                    sel.set_options(self._app._build_task_type_options())
                except Exception:
                    pass
                self._app._refresh_queue_view()
            self._app._persist_queue()
            return {
                "name": saved.name,
                "old_name": existing.name,
                "description": "",
                "readonly": False,
                "code": saved.code,
            }

        renamed = self._run_on_ui(_do)
        self.push_state()
        return renamed

    def delete_script(self, name: str) -> bool:
        def _do() -> bool:
            from textual.widgets import Select

            ok = bool(self._app._script_store.delete(name))
            if ok and self._app.is_mounted:
                try:
                    sel = self._app.query_one("#select-task-type", Select)
                    sel.set_options(self._app._build_task_type_options())
                except Exception:
                    pass
            return ok

        return self._run_on_ui(_do)

    def validate_dsl(self, code: str) -> dict[str, Any]:
        if not code.strip():
            return {"ok": True, "mode": "", "error": None}
        try:
            validate_script(code)
            mode = "高层 .oas" if is_high_level_dsl(code) else "底层 IR"
            return {"ok": True, "mode": mode, "error": None}
        except ScriptError as exc:
            return {"ok": False, "mode": "", "error": str(exc)}

    def complete_dsl(
        self, code: str, row: int, col: int, *, explicit: bool = True
    ) -> dict[str, Any]:
        start_col, items = get_completions(code, row, col, explicit=explicit)
        hint = get_code_hint(code, row, col)
        return {
            "start_col": start_col,
            "hint": hint,
            "items": [asdict(it) for it in items[:20]],
        }

    def translate_nl(
        self,
        text: str,
        *,
        answers: Optional[dict[str, Any]] = None,
        output_style: str = "zh",
    ) -> dict[str, Any]:
        return translate_natural_language(
            text, answers=answers, output_style=output_style
        )


class TuiRemoteManager:
    """管理 TUI 内嵌远程遥控 HTTP/SSE 服务与 Cloudflare 公网隧道的生命周期。"""

    def __init__(self, app: Any, *, port: int = 17890) -> None:
        self.bridge = TuiRemoteBridge(app)
        self._preferred_port = port
        self._server: Optional[GuiHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.local_url: str = ""
        self.remote_urls: list[str] = []
        self.remote_endpoints: list[dict[str, str]] = []
        self.token: str = ""
        self.tunnel: dict[str, Any] = {}

    @property
    def is_running(self) -> bool:
        return self._server is not None and self._thread is not None and self._thread.is_alive()

    def _refresh_endpoints(self) -> None:
        if self._server is None:
            self.local_url = ""
            self.remote_urls = []
            self.remote_endpoints = []
            self.token = ""
            self.tunnel = {}
            return
        tunnel_status = self._server.tunnel_manager.status_dict(
            token=self._server.auth_token
        )
        payload = build_pairing_payload(
            port=self._server.server_address[1],
            token=self._server.auth_token,
            remote_enabled=self._server.remote_enabled,
            tunnel=tunnel_status,
        )
        self.local_url = payload["local_url"]
        self.remote_urls = list(payload["remote_urls"])
        self.remote_endpoints = list(payload["remote_endpoints"])
        self.token = payload["token"]
        self.tunnel = dict(payload["tunnel"])

    def start(
        self,
        *,
        host: str = "0.0.0.0",
        port: Optional[int] = None,
        with_tunnel: bool = True,
    ) -> dict[str, Any]:
        if self.is_running:
            return self.info()
        target_port = self._preferred_port if port is None else port
        try:
            server, _local_url, _remote_urls, _token = create_gui_server(
                self.bridge,
                host=host,
                port=target_port,
            )
        except OSError:
            # 默认端口被占用时自动回退到随机空闲端口
            server, _local_url, _remote_urls, _token = create_gui_server(
                self.bridge,
                host=host,
                port=0,
            )
        self._server = server
        self._thread = threading.Thread(
            target=server.serve_forever,
            name="onmyoji-tui-remote",
            daemon=True,
        )
        self._thread.start()
        if with_tunnel:
            server.tunnel_manager.start(server.server_address[1], wait_seconds=0.0)
        self._refresh_endpoints()
        return self.info()

    def start_tunnel(self) -> dict[str, Any]:
        if not self.is_running or self._server is None:
            raise RuntimeError("远程遥控尚未开启")
        self._server.tunnel_manager.start(
            self._server.server_address[1], wait_seconds=0.0
        )
        self._refresh_endpoints()
        return self.info()

    def stop_tunnel(self) -> dict[str, Any]:
        if not self.is_running or self._server is None:
            return self.info()
        self._server.tunnel_manager.stop()
        self._refresh_endpoints()
        return self.info()

    def reset_token(self) -> dict[str, Any]:
        if not self.is_running or self._server is None:
            raise RuntimeError("远程遥控尚未开启")
        self._server.rotate_token()
        self._refresh_endpoints()
        return self.info()

    def stop(self) -> None:
        server = self._server
        self._server = None
        if server is not None:
            try:
                server.tunnel_manager.stop()
            except Exception:
                pass
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
        self.local_url = ""
        self.remote_urls = []
        self.remote_endpoints = []
        self.token = ""
        self.tunnel = {}

    def info(self) -> dict[str, Any]:
        if self.is_running:
            self._refresh_endpoints()
        return {
            "running": self.is_running,
            "local_url": self.local_url,
            "remote_urls": list(self.remote_urls),
            "remote_endpoints": list(self.remote_endpoints),
            "token": self.token,
            "tunnel": dict(self.tunnel),
        }
