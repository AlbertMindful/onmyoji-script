"""GUI / 手机远程遥控后端服务层（直接复用 QueueExecutor、AutoScheduleManager 与 DSL 引擎）。"""

from __future__ import annotations

from collections import deque
from dataclasses import asdict
import logging
from pathlib import Path
import queue
import re
import threading
import time
from typing import Any, Callable, Optional

from onmyoji.bot import Bot
from onmyoji.capturer import ADBCapturer
from onmyoji.controller import create_controller
from onmyoji.debug_recorder import DebugFlightRecorder
from onmyoji.device import connect_adb_device
from onmyoji.dsl import (
    CHINESE_SCRIPT_TEMPLATE,
    DEFAULT_SCRIPTS_FILE,
    DEFAULT_SCRIPT_TEMPLATE,
    SCRIPT_API_DOCS,
    ScriptError,
    ScriptStore,
    _CALL_SIGNATURES,
    _HL_CLAUSE_HINTS,
    _PARAM_HINTS,
    _SYMBOL_HINTS,
    get_code_hint,
    get_completions,
    validate_script,
)
from onmyoji.dsl_chinese import is_chinese_dsl
from onmyoji.dsl_frontend import is_high_level_dsl
from onmyoji.dsl_nl_translator import translate_natural_language
from onmyoji.logger import DEFAULT_LOG_FILE, ROOT_LOGGER_NAME, get_logger
from onmyoji.scheduler import (
    AutoScheduleManager,
    DEFAULT_SCHEDULE_STATE_FILE,
    ScheduleProfile,
    normalize_schedule_profile,
)
from onmyoji.tasks import (
    AWAKENING_STAGE_OPTIONS,
    AwakeningDungeon,
    MonsterBuff,
    SoulDungeon,
    normalize_awakening_dungeon,
    normalize_bonuses,
    stamina_cost_for_awakening_stage,
    stamina_cost_for_stage,
)
from onmyoji.tui.queue_store import (
    DEFAULT_QUEUE_FILE,
    QueueStore,
    _serialize_queued_task,
)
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
    build_default_awakening_zone_config,
    build_default_equip_souls_config,
    build_default_exploration_config,
    build_default_realm_config,
    build_default_secret_zone_config,
    build_default_shikigami_challenge_config,
    build_default_soul_zone_config,
    build_default_wanted_quests_config,
    format_stamina_display,
    format_stamina_eta,
)

logger = get_logger("gui_server.service")


def _default_bot_factory() -> Bot:
    device = connect_adb_device(auto_launch_emulator=True)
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


def _optional_positive_int(raw: Any) -> Optional[int]:
    if raw is None or raw == "":
        return None
    try:
        val = int(raw)
        return val if val >= 1 else None
    except (TypeError, ValueError):
        return None


def build_task_from_payload(
    payload: dict[str, Any], *, script_store: ScriptStore
) -> QueuedTask:
    """将 GUI / 远程 API 提交的任务配置字典转换为 QueuedTask（与 TUI 表单参数 100% 对齐）。"""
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
        script = script_store.get(name) if name else None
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
            config=build_default_exploration_config(
                difficulty=diff,
                max_chapters=max(0, int(cfg.get("max_chapters", 2))),
                max_stamina_consume=_optional_positive_int(
                    cfg.get("max_stamina_consume")
                ),
                stop_on_realm_tickets_full=bool(
                    cfg.get("stop_on_realm_tickets_full", True)
                ),
                target_buffs=buffs,
                buff_match_mode="all" if cfg.get("buff_match_mode") == "all" else "any",
                preset_team=str(cfg.get("preset_team", "") or "").strip(),
                bonuses=normalize_bonuses(cfg.get("bonuses")),
            ),
            config_mode=ConfigMode.SIMPLE,
        )

    if task_type is TaskType.REALM_RAID:
        return QueuedTask(
            task_type=TaskType.REALM_RAID,
            config=build_default_realm_config(
                max_rounds=max(0, int(cfg.get("max_rounds", 0))),
                max_attempts_per_target=max(
                    1, int(cfg.get("max_attempts_per_target", 2))
                ),
                refresh_on_target_failed=bool(
                    cfg.get("refresh_on_target_failed", True)
                ),
                min_tickets=max(0, int(cfg.get("min_tickets", 1))),
                preset_team=str(cfg.get("preset_team", "") or "").strip(),
                bonuses=normalize_bonuses(cfg.get("bonuses")),
            ),
            config_mode=ConfigMode.SIMPLE,
        )

    if task_type is TaskType.SOUL_ZONE:
        dungeon = SoulDungeon(str(cfg.get("dungeon", SoulDungeon.OROCHI.value)))
        stage = (
            str(cfg.get("stage", dungeon.default_stage)).strip()
            or dungeon.default_stage
        )
        return QueuedTask(
            task_type=TaskType.SOUL_ZONE,
            config=build_default_soul_zone_config(
                dungeon=dungeon,
                stage=stage,
                max_battles=max(0, int(cfg.get("max_battles", 20))),
                max_stamina_consume=_optional_positive_int(
                    cfg.get("max_stamina_consume")
                ),
                min_stamina=stamina_cost_for_stage(dungeon, stage),
                stop_on_storage_full=bool(cfg.get("stop_on_storage_full", True)),
                preset_team=str(cfg.get("preset_team", "") or "").strip(),
                bonuses=normalize_bonuses(cfg.get("bonuses")),
            ),
            config_mode=ConfigMode.SIMPLE,
        )

    if task_type is TaskType.AWAKENING_ZONE:
        dungeon = normalize_awakening_dungeon(
            str(cfg.get("dungeon", AwakeningDungeon.FIRE.value))
        )
        stage = str(cfg.get("stage", "拾层")).strip() or "拾层"
        return QueuedTask(
            task_type=TaskType.AWAKENING_ZONE,
            config=build_default_awakening_zone_config(
                dungeon=dungeon,
                stage=stage,
                max_battles=max(0, int(cfg.get("max_battles", 20))),
                max_stamina_consume=_optional_positive_int(
                    cfg.get("max_stamina_consume")
                ),
                min_stamina=stamina_cost_for_awakening_stage(stage),
                preset_team=str(cfg.get("preset_team", "") or "").strip(),
                bonuses=normalize_bonuses(cfg.get("bonuses")),
            ),
            config_mode=ConfigMode.SIMPLE,
        )

    if task_type is TaskType.SECRET_ZONE:
        return QueuedTask(
            task_type=TaskType.SECRET_ZONE,
            config=build_default_secret_zone_config(
                zone_name=str(cfg.get("zone_name", "") or "").strip(),
                stage=str(cfg.get("stage", "") or "").strip(),
                max_battles=max(0, int(cfg.get("max_battles", 10))),
                stop_on_defeat=bool(cfg.get("stop_on_defeat", True)),
                preset_team=str(cfg.get("preset_team", "") or "").strip(),
            ),
            config_mode=ConfigMode.SIMPLE,
        )

    if task_type is TaskType.SHIKIGAMI_CHALLENGE:
        return QueuedTask(
            task_type=TaskType.SHIKIGAMI_CHALLENGE,
            config=build_default_shikigami_challenge_config(
                chapter_name=str(cfg.get("chapter_name", "") or "").strip(),
                shikigami_name=str(cfg.get("shikigami_name", "") or "").strip(),
                max_battles=max(0, int(cfg.get("max_battles", 1))),
                preset_team=str(cfg.get("preset_team", "") or "").strip(),
            ),
            config_mode=ConfigMode.SIMPLE,
        )

    if task_type is TaskType.WANTED_QUESTS:
        return QueuedTask(
            task_type=TaskType.WANTED_QUESTS,
            config=build_default_wanted_quests_config(
                skip_demon_seal=bool(cfg.get("skip_demon_seal", True)),
                allow_challenge_ticket=bool(cfg.get("allow_challenge_ticket", True)),
                max_bounties=max(1, int(cfg.get("max_bounties", 4))),
                max_battles=max(0, int(cfg.get("max_battles", 0))),
                preset_team=str(cfg.get("preset_team", "") or "").strip(),
            ),
            config_mode=ConfigMode.SIMPLE,
        )

    team_name = str(cfg.get("team_name", "") or "").strip()
    if not team_name:
        raise ValueError("装备御魂任务需要填写预设阵容名")
    return QueuedTask(
        task_type=TaskType.EQUIP_SOULS,
        config=build_default_equip_souls_config(
            team_name=team_name,
            group_name=str(cfg.get("group_name", "") or "").strip(),
        ),
        config_mode=ConfigMode.SIMPLE,
    )


def _build_hover_docs() -> dict[str, dict[str, str]]:
    """汇总 DSL 语法、动作、状态变量与参数说明，供前端 Hover 弹窗零延迟查询。"""
    docs: dict[str, dict[str, str]] = {}

    def _put(key: str, kind: str, detail: str) -> None:
        clean = detail
        for prefix in ("语法: ", "提示: ", "签名: "):
            if clean.startswith(prefix):
                clean = clean[len(prefix) :]
        docs[key] = {"kind": kind, "title": key, "detail": clean}

    for k, v in _PARAM_HINTS.items():
        _put(k, "param", v)
    for k, v in _CALL_SIGNATURES.items():
        _put(k, "fn", v)
    for k, v in _SYMBOL_HINTS.items():
        _put(k, "state", v)
    for k, v in _HL_CLAUSE_HINTS.items():
        _put(k, "syntax", v)

    extras = {
        "hard": ("modifier", "探索副本难度：困难章节"),
        "normal": ("modifier", "探索副本难度：普通章节"),
        "exp": ("modifier", "探索目标怪筛选：优先经验加成怪"),
        "coin": ("modifier", "探索目标怪筛选：优先金币加成怪"),
        "drop": ("modifier", "探索目标怪筛选：优先掉落加成怪"),
        "light": ("modifier", "托管节奏：保守模式（更长休整间隔）"),
        "medium": ("modifier", "托管节奏：标准模式（均衡节奏）"),
        "heavy": ("modifier", "托管节奏：高强模式（紧凑执行）"),
        "with": ("keyword", '指定出战阵容，如 with "分组/阵容"'),
        "bonus": ("keyword", "自动开启指定加成，如 bonus (soul, coin100)，结束后自动关闭"),
        "for": ("keyword", "限定执行次数，如 for 2 chapters / for 15 battles"),
        "until": ("keyword", "持续执行直到条件满足，如 until tickets == 0"),
        "while": ("keyword", "当条件成立时持续执行，如 while stamina >= 300"),
        "tickets full": ("state", "当前结界突破券已达上限（通常 30/30）"),
        "tickets empty": ("state", "当前结界突破券为 0"),
    }
    for k, (kind, detail) in extras.items():
        docs.setdefault(k, {"kind": kind, "title": k, "detail": detail})
    return docs


def _strip_comment(line: str) -> str:
    in_quote: Optional[str] = None
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_quote is not None:
            escaped = True
            continue
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
        elif ch in ("'", '"'):
            in_quote = ch
        elif ch == "#":
            return line[:idx]
    return line


def _extract_error_diagnostic(code: str, message: str) -> dict[str, Any]:
    lines = code.splitlines() or [""]
    m_line = re.search(r"(?:第\s*(\d+)\s*行|line\s+(\d+)|\bL(\d+)\b)", message, re.IGNORECASE)
    line_no = 1
    if m_line:
        raw = next(g for g in m_line.groups() if g is not None)
        line_no = max(1, min(len(lines), int(raw)))
    line_text = lines[line_no - 1]
    stripped = line_text.lstrip()
    col = len(line_text) - len(stripped)
    end_col = max(col + 1, len(line_text.rstrip()))
    m_col = re.search(r"(?:第\s*(\d+)\s*列|col(?:umn)?\s*(\d+))", message, re.IGNORECASE)
    if m_col:
        raw_col = next(g for g in m_col.groups() if g is not None)
        col = max(0, min(len(line_text), int(raw_col) - 1))
        end_col = max(col + 1, min(len(line_text), col + 6))
    return {
        "severity": "error",
        "line": line_no,
        "col": col,
        "end_col": end_col,
        "message": message,
    }


def _lint_oas_warnings(code: str) -> list[dict[str, Any]]:
    """对高层 .oas 脚本执行轻量静态检查，输出非阻断黄线警告。"""
    warnings: list[dict[str, Any]] = []
    raw_lines = code.splitlines()
    clean_lines = [_strip_comment(l) for l in raw_lines]

    has_stop_when = any(
        re.match(r"^\s*stop\s+when\b", cl) for cl in clean_lines
    )

    in_params = False
    params_indent = 0
    in_finally = False
    finally_indent = 0
    declared_params: list[tuple[str, int, int, int]] = []
    non_param_text_parts: list[str] = []
    seen_whenever: set[str] = set()

    for idx, cl in enumerate(clean_lines):
        line_no = idx + 1
        stripped = cl.strip()
        if not stripped:
            continue
        indent = len(cl) - len(cl.lstrip())

        if in_params and indent <= params_indent:
            in_params = False
        if in_finally and indent <= finally_indent:
            in_finally = False

        if re.match(r"^params\s*:\s*$", stripped):
            in_params = True
            params_indent = indent
            continue
        if re.match(r"^finally\s*:\s*$", stripped):
            in_finally = True
            finally_indent = indent
            continue

        if in_params:
            pm = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=", stripped)
            if pm:
                name = pm.group(1)
                declared_params.append((name, line_no, indent, indent + len(name)))
            continue

        non_param_text_parts.append(cl)

        # 1. 无限 repeat: 缺少 stop when 护栏
        if not has_stop_when and re.match(r"^repeat\s*:\s*$", stripped):
            warnings.append(
                {
                    "severity": "warning",
                    "line": line_no,
                    "col": indent,
                    "end_col": indent + len("repeat:"),
                    "message": "未设置 stop when 护栏，无限 repeat: 会持续执行直到手动停止",
                }
            )

        # 2. shutdown 未放在 finally: 块中
        if not in_finally and re.match(r"^shutdown(?:\s+emulator)?\b", stripped):
            token = "shutdown emulator" if stripped.startswith("shutdown emulator") else "shutdown"
            warnings.append(
                {
                    "severity": "warning",
                    "line": line_no,
                    "col": indent,
                    "end_col": indent + len(token),
                    "message": "建议将 shutdown 放在 finally: 收尾块中，避免触发护栏或异常时漏执行",
                }
            )

        # 3. 重复的 whenever 条件
        wm = re.match(r"^whenever\s+(.+?)\s*:\s*$", stripped)
        if wm:
            norm_cond = re.sub(r"\s+", " ", wm.group(1).strip())
            if norm_cond in seen_whenever:
                warnings.append(
                    {
                        "severity": "warning",
                        "line": line_no,
                        "col": indent,
                        "end_col": indent + len(stripped),
                        "message": f"重复的 whenever 条件（{norm_cond}），可能与上方守护块冲突",
                    }
                )
            else:
                seen_whenever.add(norm_cond)

        # 4. wait 0s / sleep 0 无效等待
        zm = re.match(r"^(wait|sleep)\s+0(?:\.0+)?(?:ms|s|m|h|min)?\b", stripped)
        if zm:
            warnings.append(
                {
                    "severity": "warning",
                    "line": line_no,
                    "col": indent,
                    "end_col": indent + len(zm.group(0)),
                    "message": "等待时长为 0，此语句无实际效果",
                }
            )

    # 5. params 中声明但未引用的参数
    body_text = "\n".join(non_param_text_parts)
    for name, line_no, col, end_col in declared_params:
        if not re.search(rf"\b{re.escape(name)}\b", body_text):
            warnings.append(
                {
                    "severity": "warning",
                    "line": line_no,
                    "col": col,
                    "end_col": end_col,
                    "message": f"参数 '{name}' 已声明但正文未引用",
                }
            )

    warnings.sort(key=lambda d: (d["line"], d["col"]))
    return warnings


def build_ui_metadata(*, log_file: Optional[Path] = DEFAULT_LOG_FILE) -> dict[str, Any]:
    """返回前端表单选项、DSL 帮助文档与日志路径等元数据。"""
    return {
        "soul_dungeons": [
            {
                "value": d.value,
                "label": d.value,
                "default_stage": d.default_stage,
                "stages": [
                    {"label": label, "value": val} for label, val in d.stage_options
                ],
            }
            for d in SoulDungeon
        ],
        "awakening_dungeons": [
            {"value": d.value, "label": d.value} for d in AwakeningDungeon
        ],
        "awakening_stages": [
            {"label": label, "value": val} for label, val in AWAKENING_STAGE_OPTIONS
        ],
        "script_api_docs": SCRIPT_API_DOCS,
        "hover_docs": _build_hover_docs(),
        "log_file": str(log_file) if log_file is not None else "",
    }


def serialize_task_item(idx: int, task: QueuedTask) -> dict[str, Any]:
    serialized = _serialize_queued_task(task)
    return {
        "index": idx,
        "id": task.task_id,
        "task_type": task.task_type.value,
        "label": task.task_type.label,
        "summary": task.config_summary(),
        "status": task.status.value,
        "result_summary": task.result_summary,
        "config": serialized.get("config", {}),
    }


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

        self._logs: deque[dict[str, Any]] = deque(maxlen=1000)
        self._log_seq: int = 0
        self._subscribers: set[queue.Queue[dict[str, Any]]] = set()
        self._log_handler: Optional[TUILogHandler] = None
        if attach_root_logger:
            self._log_handler = TUILogHandler(self._on_log_record, level=logging.DEBUG)
            logging.getLogger(ROOT_LOGGER_NAME).addHandler(self._log_handler)

    def close(self) -> None:
        if self._log_handler is not None:
            logging.getLogger(ROOT_LOGGER_NAME).removeHandler(self._log_handler)
            self._log_handler = None
        if self.is_running():
            self.stop()

    def get_meta(self) -> dict[str, Any]:
        return build_ui_metadata(log_file=self._log_file)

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
        state_to_broadcast: Optional[dict[str, Any]] = None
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

            if (
                level >= logging.INFO
                and self._snapshot.run_state is RunState.RUNNING
                and not self._controller.is_paused
                and self._snapshot.current_scene not in ("已离线", "夜间休眠")
                and (
                    logger_name.startswith("onmyoji.tasks")
                    or logger_name.startswith("onmyoji.bot")
                    or logger_name.startswith("onmyoji.dsl")
                    or logger_name.startswith("onmyoji.humanizer")
                    or logger_name.startswith("onmyoji.device")
                )
            ):
                first_line = raw_msg.strip().splitlines()[0] if raw_msg.strip() else ""
                if first_line and first_line != self._snapshot.progress_text:
                    self._snapshot.progress_text = first_line
                    state_to_broadcast = self.get_state()

        self._broadcast("log", entry)
        if state_to_broadcast is not None:
            self._broadcast("state", state_to_broadcast)

    # ------------------------------------------------------------------
    # 状态快照序列化
    # ------------------------------------------------------------------
    def is_running(self) -> bool:
        with self._lock:
            return self._worker is not None and self._worker.is_alive()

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
                    serialize_task_item(i, t) for i, t in enumerate(self._tasks)
                ],
            }

    def get_logs(self, *, min_level: int = logging.INFO, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            items = [e for e in self._logs if e["level_no"] >= min_level]
            return items[-max(1, min(limit, 1000)) :]

    def clear_logs(self) -> dict[str, Any]:
        with self._lock:
            self._logs.clear()
        return {"cleared": True}

    # ------------------------------------------------------------------
    # 托管模式与执行控制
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
            self._sync_external_scripts_locked()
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
                progress_text="正在启动...",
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
            self._snapshot.progress_text = "正在停止..."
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
            task = build_task_from_payload(payload, script_store=self._script_store)
            self._tasks.append(task)
            self._persist_queue()
            state = self.get_state()
        self._broadcast("state", state)
        return state

    def update_task(self, index: int, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._ensure_not_running()
            if not (0 <= index < len(self._tasks)):
                raise ValueError("任务索引越界")
            task = build_task_from_payload(payload, script_store=self._script_store)
            self._tasks[index] = task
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

    # ------------------------------------------------------------------
    # .oas 脚本库与实时语法检查 / 补全
    # ------------------------------------------------------------------
    def _sync_external_scripts_locked(self) -> None:
        if not self._script_store.reload_if_changed():
            return
        updated = False
        for t in self._tasks:
            if isinstance(t.config, CustomScriptConfig):
                latest = self._script_store.get(t.config.name)
                if latest is not None and latest.code != t.config.code:
                    t.config = CustomScriptConfig(name=latest.name, code=latest.code)
                    updated = True
        if updated:
            self._persist_queue()

    def list_scripts(self) -> list[dict[str, Any]]:
        with self._lock:
            self._sync_external_scripts_locked()
            return [
                {
                    "name": s.name,
                    "description": "",
                    "readonly": False,
                    "code": s.code,
                }
                for s in self._script_store.list_all()
            ]

    def get_script(self, name: str) -> Optional[dict[str, Any]]:
        with self._lock:
            self._sync_external_scripts_locked()
            s = self._script_store.get(name)
            if s is None:
                return None
            return {
                "name": s.name,
                "description": "",
                "readonly": False,
                "code": s.code,
            }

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
        with self._lock:
            saved = self._script_store.save(clean_name, code)
            for t in self._tasks:
                if (
                    t.task_type is TaskType.CUSTOM_SCRIPT
                    and isinstance(t.config, CustomScriptConfig)
                    and t.config.name == saved.name
                ):
                    t.config = CustomScriptConfig(name=saved.name, code=saved.code)
            self._persist_queue()
            state = self.get_state()
        self._broadcast("state", state)
        return {
            "name": saved.name,
            "description": "",
            "readonly": False,
            "code": saved.code,
        }

    def rename_script(self, old_name: str, new_name: str) -> dict[str, Any]:
        old_clean = old_name.strip()
        new_clean = new_name.strip()
        if not old_clean:
            raise ValueError("原脚本名称不能为空")
        if not new_clean:
            raise ValueError("新脚本名称不能为空")
        with self._lock:
            self._sync_external_scripts_locked()
            existing = self._script_store.get(old_clean)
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
            if self._script_store.get(new_clean) is not None:
                raise ValueError(f"已存在同名脚本: {new_clean}")
            saved = self._script_store.save(new_clean, existing.code)
            self._script_store.delete(existing.name)
            for t in self._tasks:
                if (
                    t.task_type is TaskType.CUSTOM_SCRIPT
                    and isinstance(t.config, CustomScriptConfig)
                    and t.config.name == existing.name
                ):
                    t.config = CustomScriptConfig(name=saved.name, code=saved.code)
            self._persist_queue()
            state = self.get_state()
        self._broadcast("state", state)
        return {
            "name": saved.name,
            "old_name": existing.name,
            "description": "",
            "readonly": False,
            "code": saved.code,
        }

    def delete_script(self, name: str) -> bool:
        with self._lock:
            return bool(self._script_store.delete(name))

    def validate_dsl(self, code: str) -> dict[str, Any]:
        if not code.strip():
            return {"ok": True, "mode": "", "error": None, "diagnostics": []}
        try:
            validate_script(code)
            zh_mode = is_chinese_dsl(code)
            high_level = is_high_level_dsl(code)
            mode = "中文 .oas" if zh_mode else ("高层 .oas" if high_level else "底层 IR")
            warnings = _lint_oas_warnings(code) if high_level else []
            return {"ok": True, "mode": mode, "error": None, "diagnostics": warnings}
        except ScriptError as exc:
            msg = str(exc)
            diag = _extract_error_diagnostic(code, msg)
            return {"ok": False, "mode": "", "error": msg, "diagnostics": [diag]}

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
