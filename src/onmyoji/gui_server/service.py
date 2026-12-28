"""GUI / 手机远程遥控后端服务层（直接复用 QueueExecutor、AutoScheduleManager 与 DSL 引擎）。"""

from __future__ import annotations

from collections import deque
from dataclasses import asdict
import logging
from pathlib import Path
import queue
import threading
import time
from typing import Any, Callable, Optional

from onmyoji.bot import Bot
from onmyoji.capturer import ADBCapturer
from onmyoji.controller import create_controller
from onmyoji.debug_recorder import DebugFlightRecorder
from onmyoji.device import connect_adb_device
from onmyoji.dsl import (
    DEFAULT_SCRIPTS_FILE,
    DEFAULT_SCRIPT_TEMPLATE,
    ScriptError,
    ScriptStore,
    get_code_hint,
    get_completions,
    list_builtin_scripts,
    validate_script,
)
from onmyoji.logger import DEFAULT_LOG_FILE, ROOT_LOGGER_NAME, get_logger
from onmyoji.scheduler import (
    AutoScheduleManager,
    DEFAULT_SCHEDULE_STATE_FILE,
    ScheduleProfile,
    normalize_schedule_profile,
)
from onmyoji.tasks import (
    AwakeningDungeon,
    AwakeningZoneConfig,
    EquipSoulsConfig,
    ExplorationConfig,
    MonsterBuff,
    RealmRaidConfig,
    SecretZoneConfig,
    ShikigamiChallengeConfig,
    SoulDungeon,
    SoulZoneConfig,
    WantedQuestsConfig,
    normalize_awakening_dungeon,
    normalize_bonuses,
)
from onmyoji.tui.queue_store import DEFAULT_QUEUE_FILE, QueueStore
from onmyoji.tui.runner import (
    ConfigMode,
    CustomScriptConfig,
    ExecutionController,
    QueuedTask,
    QueueExecutor,
    RunState,
    RuntimeSnapshot,
    TUILogHandler,
    TaskStatus,
    TaskType,
    format_stamina_display,
    format_stamina_eta,
)

logger = get_logger("gui_server.service")


def _default_bot_factory() -> Bot:
    device = connect_adb_device()
    return Bot(ADBCapturer(device), create_controller(device))


def _format_duration(started_at: Optional[float], finished_at: Optional[float]) -> str:
    if started_at is None:
        return "00:00:00"
    end = finished_at if finished_at is not None else time.monotonic()
    total = max(0, int(end - started_at))
    hours, rem = divmod(total, 3600)
    minutes, seconds = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def _elapsed_seconds(started_at: Optional[float], finished_at: Optional[float]) -> float:
    if started_at is None:
        return 0.0
    end = finished_at if finished_at is not None else time.monotonic()
    return max(0.0, end - started_at)


class GuiBackendService:
    """线程安全的桌面 GUI 与手机远程遥控状态管理引擎。"""

    def __init__(
        self,
        *,
        bot_factory: Callable[[], Bot] = _default_bot_factory,
        queue_file: Optional[Path] = DEFAULT_QUEUE_FILE,
        scripts_file: Optional[Path] = DEFAULT_SCRIPTS_FILE,
        schedule_state_file: Optional[Path] = DEFAULT_SCHEDULE_STATE_FILE,
        log_file: Optional[Path] = DEFAULT_LOG_FILE,
        attach_root_logger: bool = True,
        executor_kwargs: Optional[dict[str, Any]] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._bot_factory = bot_factory
        self._log_file = log_file
        self._schedule_state_file = schedule_state_file
        self._executor_kwargs = dict(executor_kwargs or {})

        self._script_store = ScriptStore(scripts_file)
        self._queue_store = QueueStore(queue_file)
        self._tasks, self._return_to_courtyard = self._queue_store.load(
            script_store=self._script_store
        )
        self._schedule_profile: ScheduleProfile = (
            self._queue_store.load_schedule_profile()
        )
        self._active_schedule_manager: Optional[AutoScheduleManager] = None
        self._controller = ExecutionController()
        self._worker: Optional[threading.Thread] = None
        self._snapshot = RuntimeSnapshot(
            schedule_profile=self._schedule_profile.label,
        )

        self._logs: deque[dict[str, Any]] = deque(maxlen=400)
        self._log_seq: int = 0
        self._subscribers: set[queue.Queue[dict[str, Any]]] = set()
        self._log_handler: Optional[TUILogHandler] = None
        if attach_root_logger:
            self._log_handler = TUILogHandler(self._on_log_record, level=logging.INFO)
            logging.getLogger(ROOT_LOGGER_NAME).addHandler(self._log_handler)

    def close(self) -> None:
        if self._log_handler is not None:
            logging.getLogger(ROOT_LOGGER_NAME).removeHandler(self._log_handler)
            self._log_handler = None
        if self.is_running():
            self.stop()

    # ------------------------------------------------------------------
    # SSE 订阅与事件广播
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
            subscribers = list(self._subscribers)
        for q in subscribers:
            try:
                q.put_nowait(payload)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except queue.Empty:
                    pass

    def _on_log_record(
        self, level: int, logger_name: str, raw_msg: str, formatted: str
    ) -> None:
        with self._lock:
            self._log_seq += 1
            entry = {
                "id": self._log_seq,
                "level": logging.getLevelName(level),
                "level_no": level,
                "logger": logger_name,
                "message": raw_msg.strip(),
                "formatted": formatted,
            }
            self._logs.append(entry)
        self._broadcast("log", entry)

    # ------------------------------------------------------------------
    # 状态快照序列化
    # ------------------------------------------------------------------
    def is_running(self) -> bool:
        with self._lock:
            return self._worker is not None and self._worker.is_alive()

    def _serialize_task(self, idx: int, task: QueuedTask) -> dict[str, Any]:
        return {
            "index": idx,
            "id": task.task_id,
            "task_type": task.task_type.value,
            "label": task.task_type.label,
            "summary": task.config_summary(),
            "status": task.status.value,
            "result_summary": task.result_summary,
        }

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            snap = self._snapshot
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
                "is_running": self.is_running(),
                "is_paused": self._controller.is_paused,
                "current_index": snap.current_index,
                "total_tasks": len(self._tasks),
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
                "schedule_profile": self._schedule_profile.value,
                "schedule_profile_label": self._schedule_profile.label,
                "return_to_courtyard": self._return_to_courtyard,
                "tasks": [
                    self._serialize_task(i, t) for i, t in enumerate(self._tasks)
                ],
            }

    def get_logs(self, *, min_level: int = logging.INFO, limit: int = 120) -> list[dict[str, Any]]:
        with self._lock:
            items = [e for e in self._logs if e["level_no"] >= min_level]
            return items[-max(1, min(limit, 400)) :]

    # ------------------------------------------------------------------
    # 托管节奏与执行控制
    # ------------------------------------------------------------------
    def set_schedule_profile(self, raw_profile: str) -> dict[str, Any]:
        profile = normalize_schedule_profile(raw_profile)
        with self._lock:
            self._schedule_profile = profile
            self._snapshot.schedule_profile = profile.label
            if self._active_schedule_manager is not None:
                self._active_schedule_manager.set_profile(profile)
                self._snapshot.schedule_daily_active_hours = (
                    self._active_schedule_manager.expected_daily_active_hours
                )
            self._queue_store.save(
                self._tasks,
                return_to_courtyard=self._return_to_courtyard,
                schedule_profile=self._schedule_profile,
            )
            state = self.get_state()
        self._broadcast("state", state)
        return state

    def start(self) -> dict[str, Any]:
        with self._lock:
            if self.is_running():
                return self.get_state()
            if not self._tasks:
                raise ValueError("执行队列为空，请先添加至少一个任务")
            for task in self._tasks:
                task.status = TaskStatus.PENDING
                task.result_summary = ""
            self._controller.reset()
            self._snapshot = RuntimeSnapshot(
                run_state=RunState.RUNNING,
                total_tasks=len(self._tasks),
                started_at=time.monotonic(),
                progress_text="正在启动执行引擎...",
                schedule_profile=self._schedule_profile.label,
            )
            schedule_manager = AutoScheduleManager(
                profile=self._schedule_profile,
                state_path=self._schedule_state_file,
                on_profile_changed=self._on_worker_schedule_profile_changed,
            )
            self._active_schedule_manager = schedule_manager
            self._snapshot.schedule_daily_active_hours = (
                schedule_manager.expected_daily_active_hours
            )

            kwargs = dict(self._executor_kwargs)
            if self._log_file is not None and "debug_recorder" not in kwargs:
                kwargs["debug_recorder"] = DebugFlightRecorder(
                    base_dir=Path(self._log_file).parent / "incidents"
                )
            executor = QueueExecutor(
                self._bot_factory,
                self._controller,
                on_snapshot=self._on_worker_snapshot,
                on_task_update=self._on_worker_task_update,
                return_to_courtyard_on_finish=self._return_to_courtyard,
                schedule_manager=schedule_manager,
                on_schedule_profile_changed=self._on_worker_schedule_profile_changed,
                **kwargs,
            )
            run_tasks = list(self._tasks)

            def _worker_main() -> None:
                try:
                    executor.run_queue(run_tasks)
                finally:
                    with self._lock:
                        self._active_schedule_manager = None
                        if self._snapshot.run_state is not RunState.IDLE:
                            self._snapshot.run_state = RunState.IDLE
                            self._snapshot.finished_at = time.monotonic()
                        state = self.get_state()
                    self._broadcast("state", state)

            self._worker = threading.Thread(
                target=_worker_main, name="onmyoji-gui-worker", daemon=True
            )
            self._worker.start()
            state = self.get_state()
        self._broadcast("state", state)
        return state

    def pause(self) -> dict[str, Any]:
        with self._lock:
            if not self.is_running():
                return self.get_state()
            self._controller.pause()
            self._snapshot.run_state = RunState.PAUSED
            self._snapshot.progress_text = "已暂停"
            state = self.get_state()
        self._broadcast("state", state)
        return state

    def resume(self) -> dict[str, Any]:
        with self._lock:
            if not self.is_running():
                return self.get_state()
            self._controller.resume()
            self._snapshot.run_state = RunState.RUNNING
            self._snapshot.progress_text = "已恢复运行"
            state = self.get_state()
        self._broadcast("state", state)
        return state

    def stop(self) -> dict[str, Any]:
        with self._lock:
            if not self.is_running():
                return self.get_state()
            self._controller.request_stop()
            self._snapshot.run_state = RunState.STOPPING
            self._snapshot.progress_text = "正在安全停止..."
            state = self.get_state()
        self._broadcast("state", state)
        return state

    def _on_worker_snapshot(self, snapshot: RuntimeSnapshot) -> None:
        with self._lock:
            if self._controller.is_paused and snapshot.run_state is RunState.RUNNING:
                snapshot.run_state = RunState.PAUSED
            self._snapshot = snapshot
            state = self.get_state()
        self._broadcast("state", state)

    def _on_worker_task_update(self, idx: int, task: QueuedTask) -> None:
        with self._lock:
            state = self.get_state()
        self._broadcast("state", state)

    def _on_worker_schedule_profile_changed(self, profile: ScheduleProfile) -> None:
        with self._lock:
            self._schedule_profile = profile
            self._snapshot.schedule_profile = profile.label
            self._queue_store.save(
                self._tasks,
                return_to_courtyard=self._return_to_courtyard,
                schedule_profile=self._schedule_profile,
            )
            state = self.get_state()
        self._broadcast("state", state)

    # ------------------------------------------------------------------
    # 队列编排（运行中锁定写操作）
    # ------------------------------------------------------------------
    def _ensure_not_running(self) -> None:
        if self.is_running():
            raise ValueError("运行中暂不支持修改队列，请先停止运行")

    def _persist_queue(self) -> None:
        self._queue_store.save(
            self._tasks,
            return_to_courtyard=self._return_to_courtyard,
            schedule_profile=self._schedule_profile,
        )

    def set_return_to_courtyard(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            self._return_to_courtyard = bool(enabled)
            self._persist_queue()
            state = self.get_state()
        self._broadcast("state", state)
        return state

    def add_task(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._ensure_not_running()
            task = self._build_task_from_payload(payload)
            self._tasks.append(task)
            self._persist_queue()
            state = self.get_state()
        self._broadcast("state", state)
        return state

    def move_task(self, index: int, delta: int) -> dict[str, Any]:
        with self._lock:
            self._ensure_not_running()
            target = index + delta
            if not (0 <= index < len(self._tasks) and 0 <= target < len(self._tasks)):
                return self.get_state()
            self._tasks[index], self._tasks[target] = (
                self._tasks[target],
                self._tasks[index],
            )
            self._persist_queue()
            state = self.get_state()
        self._broadcast("state", state)
        return state

    def delete_task(self, index: int) -> dict[str, Any]:
        with self._lock:
            self._ensure_not_running()
            if not (0 <= index < len(self._tasks)):
                raise ValueError("任务索引越界")
            self._tasks.pop(index)
            self._persist_queue()
            state = self.get_state()
        self._broadcast("state", state)
        return state

    def clear_queue(self) -> dict[str, Any]:
        with self._lock:
            self._ensure_not_running()
            self._tasks.clear()
            self._persist_queue()
            state = self.get_state()
        self._broadcast("state", state)
        return state

    def _build_task_from_payload(self, payload: dict[str, Any]) -> QueuedTask:
        raw_type = str(payload.get("task_type", "")).strip()
        cfg = payload.get("config") or {}
        if not isinstance(cfg, dict):
            cfg = {}
        try:
            task_type = TaskType(raw_type)
        except ValueError as exc:
            raise ValueError(f"不支持的任务类型: {raw_type}") from exc

        if task_type is TaskType.CUSTOM_SCRIPT:
            name = str(cfg.get("name", "")).strip()
            script = self._script_store.get(name) if name else None
            if script is None and name:
                script = next(
                    (s for s in list_builtin_scripts() if s.name == name), None
                )
            code = str(cfg.get("code", "")).strip() or (script.code if script else "")
            if not name or not code:
                raise ValueError("请选择或提供有效的自定义脚本")
            validate_script(code)
            return QueuedTask(
                task_type=TaskType.CUSTOM_SCRIPT,
                config=CustomScriptConfig(name=name, code=code),
                config_mode=ConfigMode.SIMPLE,
            )

        if task_type is TaskType.EXPLORATION:
            diff = "普通" if cfg.get("difficulty") == "普通" else "困难"
            raw_buffs = cfg.get("target_buffs")
            buffs = (
                tuple(MonsterBuff(b) for b in raw_buffs)
                if isinstance(raw_buffs, list) and raw_buffs
                else None
            )
            return QueuedTask(
                task_type=TaskType.EXPLORATION,
                config=ExplorationConfig(
                    difficulty=diff,
                    max_chapters=max(0, int(cfg.get("max_chapters", 2))),
                    stop_on_realm_tickets_full=bool(
                        cfg.get("stop_on_realm_tickets_full", True)
                    ),
                    target_buffs=buffs,
                    preset_team=str(cfg.get("preset_team", "") or "").strip(),
                    bonuses=normalize_bonuses(cfg.get("bonuses")),
                ),
            )

        if task_type is TaskType.REALM_RAID:
            return QueuedTask(
                task_type=TaskType.REALM_RAID,
                config=RealmRaidConfig(
                    max_rounds=max(0, int(cfg.get("max_rounds", 0))),
                    max_attempts_per_target=max(
                        1, int(cfg.get("max_attempts_per_target", 2))
                    ),
                    preset_team=str(cfg.get("preset_team", "") or "").strip(),
                    bonuses=normalize_bonuses(cfg.get("bonuses")),
                ),
            )

        if task_type is TaskType.SOUL_ZONE:
            dungeon = SoulDungeon(str(cfg.get("dungeon", SoulDungeon.OROCHI.value)))
            stage = str(cfg.get("stage", dungeon.default_stage)).strip() or dungeon.default_stage
            return QueuedTask(
                task_type=TaskType.SOUL_ZONE,
                config=SoulZoneConfig(
                    dungeon=dungeon,
                    stage=stage,
                    max_battles=max(0, int(cfg.get("max_battles", 20))),
                    preset_team=str(cfg.get("preset_team", "") or "").strip(),
                    bonuses=normalize_bonuses(cfg.get("bonuses")),
                ),
            )

        if task_type is TaskType.AWAKENING_ZONE:
            dungeon = normalize_awakening_dungeon(
                str(cfg.get("dungeon", AwakeningDungeon.FIRE.value))
            )
            return QueuedTask(
                task_type=TaskType.AWAKENING_ZONE,
                config=AwakeningZoneConfig(
                    dungeon=dungeon,
                    stage=str(cfg.get("stage", "拾层")).strip() or "拾层",
                    max_battles=max(0, int(cfg.get("max_battles", 20))),
                    preset_team=str(cfg.get("preset_team", "") or "").strip(),
                    bonuses=normalize_bonuses(cfg.get("bonuses")),
                ),
            )

        if task_type is TaskType.SECRET_ZONE:
            return QueuedTask(
                task_type=TaskType.SECRET_ZONE,
                config=SecretZoneConfig(
                    zone_name=str(cfg.get("zone_name", "") or "").strip(),
                    stage=str(cfg.get("stage", "") or "").strip(),
                    max_battles=max(0, int(cfg.get("max_battles", 10))),
                    preset_team=str(cfg.get("preset_team", "") or "").strip(),
                ),
            )

        if task_type is TaskType.SHIKIGAMI_CHALLENGE:
            return QueuedTask(
                task_type=TaskType.SHIKIGAMI_CHALLENGE,
                config=ShikigamiChallengeConfig(
                    chapter_name=str(cfg.get("chapter_name", "") or "").strip(),
                    shikigami_name=str(cfg.get("shikigami_name", "") or "").strip(),
                    max_battles=max(0, int(cfg.get("max_battles", 1))),
                    preset_team=str(cfg.get("preset_team", "") or "").strip(),
                ),
            )

        if task_type is TaskType.WANTED_QUESTS:
            return QueuedTask(
                task_type=TaskType.WANTED_QUESTS,
                config=WantedQuestsConfig(
                    max_bounties=max(1, int(cfg.get("max_bounties", 4))),
                    preset_team=str(cfg.get("preset_team", "") or "").strip(),
                ),
            )

        team_name = str(cfg.get("team_name", "") or "").strip()
        if not team_name:
            raise ValueError("装备御魂任务需要填写预设阵容名")
        return QueuedTask(
            task_type=TaskType.EQUIP_SOULS,
            config=EquipSoulsConfig(
                team_name=team_name,
                group_name=str(cfg.get("group_name", "") or "").strip(),
            ),
        )

    # ------------------------------------------------------------------
    # .oas 脚本库与实时语法检查 / 补全
    # ------------------------------------------------------------------
    def list_scripts(self) -> list[dict[str, Any]]:
        with self._lock:
            result: list[dict[str, Any]] = []
            seen: set[str] = set()
            for s in self._script_store.list_all():
                seen.add(s.name)
                result.append(
                    {
                        "name": s.name,
                        "description": "",
                        "readonly": False,
                        "code": s.code,
                    }
                )
            for s in list_builtin_scripts():
                if s.name in seen:
                    continue
                result.append(
                    {
                        "name": s.name,
                        "description": "",
                        "readonly": True,
                        "code": s.code,
                    }
                )
            return result

    def get_script(self, name: str) -> Optional[dict[str, Any]]:
        with self._lock:
            s = self._script_store.get(name)
            if s is not None:
                return {
                    "name": s.name,
                    "description": "",
                    "readonly": False,
                    "code": s.code,
                }
            for b in list_builtin_scripts():
                if b.name == name:
                    return {
                        "name": b.name,
                        "description": "",
                        "readonly": True,
                        "code": b.code,
                    }
            return None

    def get_default_template(self) -> str:
        return DEFAULT_SCRIPT_TEMPLATE

    def save_script(self, name: str, code: str, description: str = "") -> dict[str, Any]:
        del description
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("脚本名称不能为空")
        validate_script(code)
        with self._lock:
            saved = self._script_store.save(clean_name, code)
            # 同步队列中同名自定义脚本代码
            for t in self._tasks:
                if (
                    t.task_type is TaskType.CUSTOM_SCRIPT
                    and isinstance(t.config, CustomScriptConfig)
                    and t.config.name == saved.name
                ):
                    t.config = CustomScriptConfig(name=saved.name, code=saved.code)
            self._persist_queue()
            return {
                "name": saved.name,
                "description": "",
                "readonly": False,
                "code": saved.code,
            }

    def delete_script(self, name: str) -> bool:
        with self._lock:
            return bool(self._script_store.delete(name))

    def validate_dsl(self, code: str) -> dict[str, Any]:
        try:
            validate_script(code)
            return {"ok": True, "error": None}
        except ScriptError as exc:
            return {"ok": False, "error": str(exc)}

    def complete_dsl(self, code: str, row: int, col: int) -> dict[str, Any]:
        start_col, items = get_completions(code, row, col, explicit=True)
        hint = get_code_hint(code, row, col)
        return {
            "start_col": start_col,
            "hint": hint,
            "items": [asdict(it) for it in items[:25]],
        }
