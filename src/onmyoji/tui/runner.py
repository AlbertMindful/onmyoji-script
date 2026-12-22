"""TUI 任务编排、暂停/恢复控制与实时状态快照引擎（与界面层解耦，便于单元测试）。"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import enum
import logging
import threading
import time
from typing import Any, Callable, Literal, Optional, Union
import uuid

from onmyoji.bot import Bot
from onmyoji.dsl import ScriptInterpreter, ScriptState
from onmyoji.exceptions import TargetNotNavigatedError
from onmyoji.humanizer import HumanBehaviorGuard
from onmyoji.logger import DEFAULT_DATE_FORMAT, DEFAULT_FORMAT, get_logger
import numpy as np

from onmyoji.tasks import (
    EquipSoulsConfig,
    EquipSoulsRunner,
    EquipSoulsStats,
    EquipSoulsStopReason,
    ExplorationConfig,
    ExplorationRunner,
    ExplorationStats,
    MailClaimer,
    MonsterBuff,
    RealmRaidConfig,
    RealmRaidRunner,
    RealmRaidStats,
    SoulDungeon,
    SoulZoneConfig,
    SoulZoneRunner,
    SoulZoneStats,
    normalize_soul_dungeon,
)
from onmyoji.types.scene import Scene
from onmyoji.types.types import Point

logger = get_logger(__name__)


_SCENE_LABELS: dict[Scene, str] = {
    Scene.TITLE_SCREEN: "启动页",
    Scene.COURTYARD: "庭院",
    Scene.MAIL: "邮箱",
    Scene.EVOKE_ROOM: "召唤屋",
    Scene.SHIKIGAMI_RECORDS: "式神录",
    Scene.SHIKIGAMI_PRESET: "队伍预设",
    Scene.EXPLORATION_MAP: "探索地图",
    Scene.EXPLORATION_CHAPTER: "探索章节",
    Scene.EXPLORATION_STAGE: "探索副本",
    Scene.REALM_RAID: "结界突破",
    Scene.BATTLE_PREPARE: "战斗准备",
    Scene.BATTLE_RUNNING: "战斗中",
    Scene.BATTLE_DEFEAT: "战斗失败",
    Scene.SOUL_ZONE: "御魂",
    Scene.SOUL_ZONE_DETAIL: "御魂详情",
    Scene.AWAKENING_ZONE: "觉醒",
    Scene.UNKNOWN: "加载中",
}

_STOP_REASON_LABELS: dict[str, str] = {
    "stamina_consumed_limit": "达体力上限",
    "insufficient_stamina": "体力不足",
    "realm_tickets_full": "突破券已满",
    "max_battles_reached": "达战斗上限",
    "max_chapters_reached": "达探索轮数",
    "no_more_monsters": "无目标怪物",
    "failed_to_enter_chapter": "进章失败",
    "unsupported_scene": "场景不支持",
    "no_tickets": "突破券不足",
    "max_rounds_reached": "达突破轮数",
    "refresh_on_cooldown": "刷新冷却中",
    "all_targets_exhausted": "目标已清完",
    "equipped": "已装备预设",
    "already_equipped": "已在使用预设",
    "preset_incomplete": "预设未完成",
    "group_not_found": "未找到分组",
    "team_not_found": "未找到阵容",
    "invalid_config": "未填阵容名",
    "failed_to_open_preset": "未打开预设",
    "insufficient_tickets": "卷轴不足",
    "storage_full": "御魂满仓",
    "stage_not_found": "未找到层数",
    "failed_to_enter_detail": "进详情失败",
    "user_stopped": "手动停止",
    "completed": "已完成",
}


def format_scene_name(scene: Scene) -> str:
    """将场景枚举转换为精简中文名，避免状态栏英文截断。"""
    return _SCENE_LABELS.get(scene, scene.name)


def format_stop_reason(reason: str) -> str:
    """将停止原因代码转换为精简中文描述。"""
    if not reason or reason == "—":
        return "—"
    if reason.startswith("error:"):
        return f"异常({reason.split(':', 1)[1]})"
    return _STOP_REASON_LABELS.get(reason, reason)


def format_stamina_display(
    current_stamina: Optional[int], consumed: int
) -> str:
    """格式化状态栏体力展示：同时呈现当前余量与累计消耗。"""
    if current_stamina is None:
        return f"--(-{consumed})" if consumed > 0 else "—"
    if current_stamina >= 10000:
        curr_str = f"{current_stamina / 10000:.1f}万"
    else:
        curr_str = str(current_stamina)
    return f"{curr_str}(-{consumed})"


def format_stamina_eta(stamina_consumed: int, elapsed_seconds: float) -> str:
    """按当前速率预估消耗 1000 / 10000 体力所需小时数（单位 h，保留 1 位小数）。"""
    if stamina_consumed <= 0 or elapsed_seconds <= 0:
        return "—"
    hours_per_stamina = (elapsed_seconds / 3600.0) / stamina_consumed
    hours_1k = hours_per_stamina * 1000.0
    hours_1w = hours_per_stamina * 10000.0
    return f"1k:{hours_1k:.1f}h/1w:{hours_1w:.1f}h"


class TaskType(enum.Enum):
    EXPLORATION = "exploration"
    REALM_RAID = "realm_raid"
    SOUL_ZONE = "soul_zone"
    EQUIP_SOULS = "equip_souls"
    CUSTOM_SCRIPT = "custom_script"

    @property
    def label(self) -> str:
        if self is TaskType.EXPLORATION:
            return "探索"
        if self is TaskType.REALM_RAID:
            return "结界突破"
        if self is TaskType.SOUL_ZONE:
            return "御魂副本"
        if self is TaskType.EQUIP_SOULS:
            return "装备御魂"
        return "自定义脚本"


@dataclass(frozen=True)
class CustomScriptConfig:
    """队列中自定义脚本任务的配置。"""

    name: str
    code: str


class ConfigMode(enum.Enum):
    SIMPLE = "simple"
    ADVANCED = "advanced"

    @property
    def label(self) -> str:
        return "简单配置" if self is ConfigMode.SIMPLE else "复杂配置"


class TaskStatus(enum.Enum):
    PENDING = "待执行"
    RUNNING = "运行中"
    PAUSED = "已暂停"
    COMPLETED = "已完成"
    STOPPED = "已停止"
    FAILED = "异常"


class RunState(enum.Enum):
    IDLE = "待机"
    RUNNING = "运行中"
    PAUSED = "已暂停"
    STOPPING = "正在停止"


class ExecutionStopped(Exception):
    """用户关闭运行开关时触发的协作式中断异常。"""


@dataclass
class QueuedTask:
    """执行顺序队列中的单个任务条目。"""

    task_type: TaskType
    config: Union[
        ExplorationConfig,
        RealmRaidConfig,
        SoulZoneConfig,
        EquipSoulsConfig,
        CustomScriptConfig,
    ]
    config_mode: ConfigMode = ConfigMode.SIMPLE
    task_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    status: TaskStatus = TaskStatus.PENDING
    result_summary: str = ""

    def config_summary(self) -> str:
        """生成面向 TUI 队列列表的精简可读配置摘要。"""
        if isinstance(self.config, CustomScriptConfig):
            lines = [ln.strip() for ln in self.config.code.splitlines() if ln.strip() and not ln.strip().startswith("#")]
            return f"{self.config.name} ({len(lines)}行脚本)"
        if isinstance(self.config, SoulZoneConfig):
            cfg = self.config
            parts = [f"{cfg.dungeon.label}·{cfg.resolved_stage}"]
            parts.append(f"{cfg.max_battles}场" if cfg.max_battles > 0 else "无限场")
            if cfg.max_stamina_consume:
                parts.append(f"体力≤{cfg.max_stamina_consume}")
            if cfg.stop_on_storage_full and cfg.dungeon in (
                SoulDungeon.OROCHI,
                SoulDungeon.HIMIKO,
            ):
                parts.append("满仓停")
            if cfg.preset_team.strip():
                parts.append(f"阵容:{cfg.preset_team.strip()}")
            if not cfg.ensure_team_locked:
                parts.append("不锁阵容")
            return " · ".join(parts)
        if isinstance(self.config, EquipSoulsConfig):
            cfg = self.config
            target = (
                f"{cfg.group_name}/{cfg.team_name}"
                if cfg.group_name.strip()
                else cfg.team_name
            )
            parts = [target or "未指定阵容"]
            if not cfg.return_after_equip:
                parts.append("留式神录")
            return " · ".join(parts)
        if isinstance(self.config, ExplorationConfig):
            cfg = self.config
            parts = [cfg.difficulty]
            parts.append(
                f"{cfg.max_chapters}轮" if cfg.max_chapters > 0 else "无限轮"
            )
            if cfg.target_buffs:
                buff_zh = {
                    MonsterBuff.EXP: "经验",
                    MonsterBuff.COIN: "金币",
                    MonsterBuff.DROP: "掉落",
                }
                names = "/".join(buff_zh[b] for b in cfg.target_buffs)
                parts.append(f"Buff:{names}")
            if cfg.max_stamina_consume:
                parts.append(f"体力≤{cfg.max_stamina_consume}")
            if cfg.stop_on_realm_tickets_full:
                parts.append("满券停")
            if cfg.preset_team.strip():
                parts.append(f"阵容:{cfg.preset_team.strip()}")
            if self.config_mode is ConfigMode.ADVANCED:
                if cfg.max_battles > 0:
                    parts.append(f"≤{cfg.max_battles}场")
                if cfg.chapter_entry_point is not None:
                    parts.append(
                        f"入口({cfg.chapter_entry_point.x},{cfg.chapter_entry_point.y})"
                    )
            return " · ".join(parts)

        cfg = self.config
        parts = []
        if cfg.max_rounds > 0:
            parts.append(f"{cfg.max_rounds}轮(满页刷新)")
        elif cfg.max_battles > 0:
            parts.append(f"{cfg.max_battles}场")
        else:
            parts.append("清光突破券")
        parts.append(f"同人≤{cfg.max_attempts_per_target}次")
        if cfg.refresh_on_target_failed and cfg.auto_refresh:
            parts.append("败即刷")
        if cfg.min_tickets > 1:
            parts.append(f"留券≥{cfg.min_tickets}")
        if cfg.preset_team.strip():
            parts.append(f"阵容:{cfg.preset_team.strip()}")
        return " · ".join(parts)


@dataclass
class RuntimeSnapshot:
    """默认状态面板展示的精简关键状态。"""

    run_state: RunState = RunState.IDLE
    current_index: int = -1
    total_tasks: int = 0
    current_task_name: str = "—"
    current_scene: str = "—"
    progress_text: str = "等待启动"
    last_stop_reason: str = "—"
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    completed_tasks: int = 0
    total_battles: int = 0
    total_wins: int = 0
    total_losses: int = 0
    current_stamina: Optional[int] = None
    stamina_consumed: int = 0
    realm_tickets: str = "—"


class ExecutionController:
    """线程安全的运行/暂停/停止协作控制器。"""

    def __init__(self) -> None:
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._state_lock = threading.Lock()

    def reset(self) -> None:
        with self._state_lock:
            self._stop_event.clear()
            self._pause_event.clear()

    def request_stop(self) -> None:
        with self._state_lock:
            self._stop_event.set()
            # 解除暂停阻塞，使工作线程立即退出
            self._pause_event.clear()

    def pause(self) -> None:
        with self._state_lock:
            if not self._stop_event.is_set():
                self._pause_event.set()

    def resume(self) -> None:
        with self._state_lock:
            self._pause_event.clear()

    @property
    def is_stopped(self) -> bool:
        return self._stop_event.is_set()

    @property
    def is_paused(self) -> bool:
        return self._pause_event.is_set() and not self._stop_event.is_set()

    def checkpoint(self) -> None:
        """在任务循环安全点响应暂停与停止信号。"""
        while self._pause_event.is_set() and not self._stop_event.is_set():
            time.sleep(0.1)
        if self._stop_event.is_set():
            raise ExecutionStopped()

    def sleep(self, seconds: float) -> None:
        """可被暂停和停止中断的协作式休眠函数，可直接注入 Runner。"""
        self.checkpoint()
        remaining = max(0.0, seconds)
        while remaining > 0:
            self.checkpoint()
            step = min(0.1, remaining)
            time.sleep(step)
            remaining -= step
        self.checkpoint()


class TUILogHandler(logging.Handler):
    """将 onmyoji 日志实时转发到 TUI 日志视图回调的 Handler。"""

    def __init__(
        self,
        callback: Callable[[int, str, str, str], None],
        level: int = logging.DEBUG,
    ) -> None:
        super().__init__(level)
        self._callback = callback
        self.setFormatter(
            logging.Formatter(fmt=DEFAULT_FORMAT, datefmt=DEFAULT_DATE_FORMAT)
        )

    def emit(self, record: logging.LogRecord) -> None:
        try:
            formatted = self.format(record)
            raw_msg = record.getMessage()
            self._callback(record.levelno, record.name, raw_msg, formatted)
        except Exception:
            self.handleError(record)


class _LiveBotProxy:
    """透明代理 Bot，实时捕获场景识别与导航事件并触发状态同步。"""

    _PROXY_ATTRS = frozenset({"_bot", "_on_scene", "_on_navigate"})

    def __init__(
        self,
        bot: Bot,
        *,
        on_scene: Callable[[Scene, Any], None],
        on_navigate: Callable[[Scene], None],
    ) -> None:
        object.__setattr__(self, "_bot", bot)
        object.__setattr__(self, "_on_scene", on_scene)
        object.__setattr__(self, "_on_navigate", on_navigate)

    def detect_current_scene(self) -> tuple[Scene, Any]:
        scene, screen = self._bot.detect_current_scene()
        self._on_scene(scene, screen)
        return scene, screen

    def navigate_to(self, target: Scene) -> Any:
        self._on_navigate(target)
        res = self._bot.navigate_to(target)
        self._on_scene(target, None)
        return res

    def __getattr__(self, name: str) -> Any:
        return getattr(self._bot, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in self._PROXY_ATTRS:
            object.__setattr__(self, name, value)
        else:
            setattr(self._bot, name, value)


def _navigate_with_control(
    bot: Any,
    target: Scene,
    controller: ExecutionController,
    *,
    retries: int = 4,
    retry_delay: float = 1.0,
    scene_wait_timeout: float = 25.0,
) -> None:
    """带暂停/停止检查与弱网重试的场景导航。"""
    for attempt in range(max(1, retries)):
        controller.checkpoint()
        deadline = time.monotonic() + max(0.0, scene_wait_timeout)
        scene, _ = bot.detect_current_scene()
        if scene == Scene.BATTLE_DEFEAT and hasattr(bot, "dismiss_battle_defeat"):
            scene = bot.dismiss_battle_defeat()
        while scene == Scene.UNKNOWN and time.monotonic() < deadline:
            controller.sleep(0.4)
            scene, _ = bot.detect_current_scene()
            if scene == Scene.BATTLE_DEFEAT and hasattr(bot, "dismiss_battle_defeat"):
                scene = bot.dismiss_battle_defeat()
        if scene == target:
            return
        try:
            bot.navigate_to(target)
            return
        except (TargetNotNavigatedError, TimeoutError):
            if attempt + 1 >= retries:
                raise
            logger.warning(
                "导航至 %s 未完成，%.1fs 后重试 (%d/%d)",
                format_scene_name(target),
                retry_delay,
                attempt + 1,
                retries,
            )
            controller.sleep(retry_delay)


class QueueExecutor:
    """按顺序执行队列中的探索 / 结界突破任务，并实时推送精简状态快照。"""

    _SAFE_BREAK_SCENES = frozenset(
        {
            Scene.COURTYARD,
            Scene.EXPLORATION_MAP,
            Scene.EXPLORATION_CHAPTER,
            Scene.EXPLORATION_STAGE,
            Scene.REALM_RAID,
            Scene.SOUL_ZONE,
            Scene.SOUL_ZONE_DETAIL,
        }
    )
    _SAFE_MAIL_SCENES = frozenset(
        {
            Scene.COURTYARD,
            Scene.EXPLORATION_MAP,
            Scene.EXPLORATION_CHAPTER,
            Scene.EXPLORATION_STAGE,
            Scene.SOUL_ZONE,
            Scene.SOUL_ZONE_DETAIL,
        }
    )

    def __init__(
        self,
        bot_factory: Callable[[], Bot],
        controller: ExecutionController,
        *,
        on_snapshot: Optional[Callable[[RuntimeSnapshot], None]] = None,
        on_task_update: Optional[Callable[[int, QueuedTask], None]] = None,
        explore_runner_factory=ExplorationRunner,
        realm_runner_factory=RealmRaidRunner,
        soul_zone_runner_factory=SoulZoneRunner,
        equip_souls_runner_factory=EquipSoulsRunner,
        return_to_courtyard_on_finish: bool = False,
        human_guard: Optional[HumanBehaviorGuard] = None,
        mail_claimer: Optional[MailClaimer] = None,
    ) -> None:
        self._bot_factory = bot_factory
        self.controller = controller
        self._on_snapshot = on_snapshot
        self._on_task_update = on_task_update
        self._explore_factory = explore_runner_factory
        self._realm_factory = realm_runner_factory
        self._soul_zone_factory = soul_zone_runner_factory
        self._equip_souls_factory = equip_souls_runner_factory
        self._return_to_courtyard = return_to_courtyard_on_finish
        self._human_guard = human_guard if human_guard is not None else HumanBehaviorGuard()
        self._mail_claimer = mail_claimer if mail_claimer is not None else MailClaimer()

    def _emit_snapshot(self, snapshot: RuntimeSnapshot) -> None:
        if self._on_snapshot is not None:
            # 发送浅拷贝，避免工作线程继续修改字段时与 UI 渲染竞态
            self._on_snapshot(replace(snapshot))

    def _emit_task(self, idx: int, task: QueuedTask) -> None:
        if self._on_task_update is not None:
            self._on_task_update(idx, task)

    def run_queue(self, tasks: list[QueuedTask]) -> RuntimeSnapshot:
        """顺序执行给定任务列表，支持中途暂停、优雅停止与运行中实时状态同步。"""
        snapshot = RuntimeSnapshot(
            run_state=RunState.RUNNING,
            total_tasks=len(tasks),
            started_at=time.monotonic(),
            progress_text="正在连接模拟器...",
        )
        self._emit_snapshot(snapshot)

        if not tasks:
            snapshot.run_state = RunState.IDLE
            snapshot.progress_text = "执行队列为空"
            self._emit_snapshot(snapshot)
            return snapshot

        self._human_guard.reset()
        self._mail_claimer.reset()
        base_battles = 0
        base_wins = 0
        base_losses = 0
        base_stamina = 0
        active_runner: Any = None
        last_scene: Scene = Scene.UNKNOWN
        last_screen: Any = None
        in_mail_claim = False
        raw_bot_ref: list[Any] = []

        def _sync_live_stats() -> None:
            stats = getattr(active_runner, "stats", None)
            if isinstance(stats, ExplorationStats):
                snapshot.total_battles = base_battles + stats.battles_completed
                snapshot.stamina_consumed = base_stamina + stats.stamina_consumed
                if stats.last_stamina is not None:
                    snapshot.current_stamina = stats.last_stamina
                if stats.last_realm_tickets is not None:
                    snapshot.realm_tickets = (
                        f"{stats.last_realm_tickets[0]}/{stats.last_realm_tickets[1]}"
                    )
            elif isinstance(stats, RealmRaidStats):
                snapshot.total_battles = base_battles + stats.battles_attempted
                snapshot.total_wins = base_wins + stats.battles_won
                snapshot.total_losses = base_losses + stats.battles_lost
                if stats.last_tickets is not None:
                    snapshot.realm_tickets = (
                        f"{stats.last_tickets[0]}/{stats.last_tickets[1]}"
                    )
            elif isinstance(stats, SoulZoneStats):
                snapshot.total_battles = base_battles + stats.battles_completed
                snapshot.total_losses = base_losses + stats.battles_lost
                snapshot.stamina_consumed = base_stamina + stats.stamina_consumed
                if stats.last_stamina is not None:
                    snapshot.current_stamina = stats.last_stamina

        def _on_live_scene(scene: Scene, screen: Any = None) -> None:
            nonlocal last_scene, last_screen
            last_scene = scene
            last_screen = screen
            snapshot.current_scene = format_scene_name(scene)
            _sync_live_stats()
            self._emit_snapshot(snapshot)

        def _on_live_navigate(target: Scene) -> None:
            snapshot.progress_text = f"导航至 {format_scene_name(target)}..."
            _sync_live_stats()
            self._emit_snapshot(snapshot)

        def _set_rest_status(msg: str) -> None:
            snapshot.progress_text = msg
            self._emit_snapshot(snapshot)

        def _live_sleep(seconds: float) -> None:
            nonlocal in_mail_claim
            _sync_live_stats()
            self._emit_snapshot(snapshot)
            scaled = self._human_guard.scale_delay(seconds)
            self.controller.sleep(scaled)
            if last_scene in self._SAFE_BREAK_SCENES:
                prev_progress = snapshot.progress_text
                rested = self._human_guard.maybe_take_break(
                    self.controller.sleep,
                    on_status=_set_rest_status,
                    is_safe_point=True,
                )
                if rested > 0:
                    snapshot.progress_text = prev_progress
                    self._emit_snapshot(snapshot)
            if (
                not in_mail_claim
                and raw_bot_ref
                and last_scene in self._SAFE_MAIL_SCENES
                and isinstance(last_screen, np.ndarray)
            ):
                in_mail_claim = True
                prev_progress = snapshot.progress_text
                try:
                    claimed = self._mail_claimer.maybe_claim(
                        raw_bot_ref[0],
                        last_screen,
                        self.controller.sleep,
                        on_status=_set_rest_status,
                    )
                    if claimed:
                        snapshot.progress_text = prev_progress
                        self._emit_snapshot(snapshot)
                finally:
                    in_mail_claim = False

        try:
            raw_bot = self._bot_factory()
            raw_bot_ref.append(raw_bot)
            bot = _LiveBotProxy(
                raw_bot,
                on_scene=_on_live_scene,
                on_navigate=_on_live_navigate,
            )
            logger.info("已连接设备，开始按顺序执行 %d 个任务", len(tasks))

            for idx, task in enumerate(tasks):
                self.controller.checkpoint()
                if idx > 0:
                    self._human_guard.task_transition_pause(
                        self.controller.sleep, on_status=_set_rest_status
                    )
                task.status = TaskStatus.RUNNING
                task.result_summary = ""
                self._emit_task(idx, task)

                snapshot.current_index = idx
                snapshot.current_task_name = (
                    f"[{idx + 1}/{len(tasks)}] {task.task_type.label}"
                )
                snapshot.progress_text = f"准备进入{task.task_type.label}..."
                self._emit_snapshot(snapshot)

                scene, _ = bot.detect_current_scene()
                if scene == Scene.TITLE_SCREEN:
                    _navigate_with_control(bot, Scene.COURTYARD, self.controller)
                    scene = Scene.COURTYARD

                if task.task_type is TaskType.EXPLORATION:
                    assert isinstance(task.config, ExplorationConfig)
                    if scene not in (
                        Scene.EXPLORATION_MAP,
                        Scene.EXPLORATION_CHAPTER,
                        Scene.EXPLORATION_STAGE,
                    ):
                        _navigate_with_control(
                            bot, Scene.EXPLORATION_MAP, self.controller
                        )
                    snapshot.progress_text = f"探索中：{task.config_summary()}"
                    self._emit_snapshot(snapshot)

                    runner = self._explore_factory(
                        bot,
                        task.config,
                        sleep_fn=_live_sleep,
                    )
                    active_runner = runner
                    try:
                        stats: ExplorationStats = runner.run()
                    finally:
                        active_runner = None

                    base_battles += stats.battles_completed
                    base_stamina += stats.stamina_consumed
                    snapshot.total_battles = base_battles
                    snapshot.stamina_consumed = base_stamina
                    if stats.last_stamina is not None:
                        snapshot.current_stamina = stats.last_stamina
                    if stats.last_realm_tickets is not None:
                        snapshot.realm_tickets = (
                            f"{stats.last_realm_tickets[0]}/{stats.last_realm_tickets[1]}"
                        )
                    snapshot.current_scene = format_scene_name(stats.stopped_scene)
                    raw_reason = (
                        stats.stop_reason.value if stats.stop_reason else "completed"
                    )
                    snapshot.last_stop_reason = format_stop_reason(raw_reason)
                    task.result_summary = (
                        f"{stats.chapters_completed}轮/{stats.battles_completed}战/"
                        f"体力-{stats.stamina_consumed}"
                    )
                elif task.task_type is TaskType.REALM_RAID:
                    assert isinstance(task.config, RealmRaidConfig)
                    if scene != Scene.REALM_RAID:
                        _navigate_with_control(
                            bot, Scene.REALM_RAID, self.controller
                        )
                    snapshot.progress_text = f"结界突破中：{task.config_summary()}"
                    self._emit_snapshot(snapshot)

                    runner = self._realm_factory(
                        bot,
                        task.config,
                        sleep_fn=_live_sleep,
                    )
                    active_runner = runner
                    try:
                        rstats: RealmRaidStats = runner.run()
                    finally:
                        active_runner = None

                    base_battles += rstats.battles_attempted
                    base_wins += rstats.battles_won
                    base_losses += rstats.battles_lost
                    snapshot.total_battles = base_battles
                    snapshot.total_wins = base_wins
                    snapshot.total_losses = base_losses
                    if rstats.last_tickets is not None:
                        snapshot.realm_tickets = (
                            f"{rstats.last_tickets[0]}/{rstats.last_tickets[1]}"
                        )
                    snapshot.current_scene = format_scene_name(rstats.stopped_scene)
                    raw_reason = (
                        rstats.stop_reason.value if rstats.stop_reason else "completed"
                    )
                    snapshot.last_stop_reason = format_stop_reason(raw_reason)
                    task.result_summary = (
                        f"胜{rstats.battles_won}/负{rstats.battles_lost}/"
                        f"刷新{rstats.refreshes}"
                    )
                elif task.task_type is TaskType.SOUL_ZONE:
                    assert isinstance(task.config, SoulZoneConfig)
                    if scene not in (Scene.SOUL_ZONE, Scene.SOUL_ZONE_DETAIL):
                        _navigate_with_control(
                            bot, Scene.SOUL_ZONE, self.controller
                        )
                    snapshot.progress_text = f"御魂中：{task.config_summary()}"
                    self._emit_snapshot(snapshot)

                    runner = self._soul_zone_factory(
                        bot,
                        task.config,
                        sleep_fn=_live_sleep,
                    )
                    active_runner = runner
                    try:
                        sstats: SoulZoneStats = runner.run()
                    finally:
                        active_runner = None

                    base_battles += sstats.battles_completed
                    base_losses += sstats.battles_lost
                    base_stamina += sstats.stamina_consumed
                    snapshot.total_battles = base_battles
                    snapshot.total_losses = base_losses
                    snapshot.stamina_consumed = base_stamina
                    if sstats.last_stamina is not None:
                        snapshot.current_stamina = sstats.last_stamina
                    snapshot.current_scene = format_scene_name(sstats.stopped_scene)
                    raw_reason = (
                        sstats.stop_reason.value if sstats.stop_reason else "completed"
                    )
                    snapshot.last_stop_reason = format_stop_reason(raw_reason)
                    if sstats.dungeon is SoulDungeon.SOUGENBI:
                        task.result_summary = f"{sstats.battles_completed}战"
                    else:
                        task.result_summary = (
                            f"{sstats.battles_completed}战/体力-{sstats.stamina_consumed}"
                        )
                elif task.task_type is TaskType.EQUIP_SOULS:
                    assert isinstance(task.config, EquipSoulsConfig)
                    snapshot.progress_text = f"装备御魂：{task.config_summary()}"
                    self._emit_snapshot(snapshot)

                    runner = self._equip_souls_factory(
                        bot,
                        task.config,
                        sleep_fn=_live_sleep,
                    )
                    active_runner = runner
                    try:
                        estats_soul: EquipSoulsStats = runner.run()
                    finally:
                        active_runner = None

                    snapshot.current_scene = format_scene_name(
                        estats_soul.stopped_scene
                    )
                    raw_reason = (
                        estats_soul.stop_reason.value
                        if estats_soul.stop_reason
                        else "completed"
                    )
                    snapshot.last_stop_reason = format_stop_reason(raw_reason)
                    if estats_soul.stop_reason is EquipSoulsStopReason.GROUP_NOT_FOUND:
                        task.result_summary = f"无此分组「{task.config.group_name}」"
                    elif estats_soul.stop_reason is EquipSoulsStopReason.TEAM_NOT_FOUND:
                        target_desc = (
                            f"{task.config.group_name}/{task.config.team_name}"
                            if task.config.group_name
                            else task.config.team_name
                        )
                        task.result_summary = f"无此阵容「{target_desc}」"
                    else:
                        task.result_summary = format_stop_reason(raw_reason)
                else:
                    assert isinstance(task.config, CustomScriptConfig)
                    snapshot.current_task_name = (
                        f"[{idx + 1}/{len(tasks)}] {task.config.name}"
                    )
                    snapshot.progress_text = f"执行脚本：{task.config.name}"
                    self._emit_snapshot(snapshot)

                    def _script_run_explore(
                        exp_cfg: ExplorationConfig,
                    ) -> ExplorationStats:
                        nonlocal active_runner, base_battles, base_stamina
                        cur_scene, _ = bot.detect_current_scene()
                        if cur_scene == Scene.TITLE_SCREEN:
                            _navigate_with_control(
                                bot, Scene.COURTYARD, self.controller
                            )
                            cur_scene = Scene.COURTYARD
                        if cur_scene not in (
                            Scene.EXPLORATION_MAP,
                            Scene.EXPLORATION_CHAPTER,
                            Scene.EXPLORATION_STAGE,
                        ):
                            _navigate_with_control(
                                bot, Scene.EXPLORATION_MAP, self.controller
                            )
                        snapshot.progress_text = (
                            f"[{task.config.name}] 探索({exp_cfg.difficulty})"
                        )
                        self._emit_snapshot(snapshot)
                        runner = self._explore_factory(
                            bot, exp_cfg, sleep_fn=_live_sleep
                        )
                        active_runner = runner
                        try:
                            estats: ExplorationStats = runner.run()
                        finally:
                            active_runner = None
                        base_battles += estats.battles_completed
                        base_stamina += estats.stamina_consumed
                        snapshot.total_battles = base_battles
                        snapshot.stamina_consumed = base_stamina
                        if estats.last_stamina is not None:
                            snapshot.current_stamina = estats.last_stamina
                        if estats.last_realm_tickets is not None:
                            snapshot.realm_tickets = (
                                f"{estats.last_realm_tickets[0]}/"
                                f"{estats.last_realm_tickets[1]}"
                            )
                        snapshot.current_scene = format_scene_name(
                            estats.stopped_scene
                        )
                        if estats.stop_reason is not None:
                            snapshot.last_stop_reason = format_stop_reason(
                                estats.stop_reason.value
                            )
                        self._emit_snapshot(snapshot)
                        return estats

                    def _script_run_realm(
                        realm_cfg: RealmRaidConfig,
                    ) -> RealmRaidStats:
                        nonlocal active_runner, base_battles, base_wins, base_losses
                        cur_scene, _ = bot.detect_current_scene()
                        if cur_scene == Scene.TITLE_SCREEN:
                            _navigate_with_control(
                                bot, Scene.COURTYARD, self.controller
                            )
                            cur_scene = Scene.COURTYARD
                        if cur_scene != Scene.REALM_RAID:
                            _navigate_with_control(
                                bot, Scene.REALM_RAID, self.controller
                            )
                        snapshot.progress_text = f"[{task.config.name}] 结界突破"
                        self._emit_snapshot(snapshot)
                        runner = self._realm_factory(
                            bot, realm_cfg, sleep_fn=_live_sleep
                        )
                        active_runner = runner
                        try:
                            rstats_local: RealmRaidStats = runner.run()
                        finally:
                            active_runner = None
                        base_battles += rstats_local.battles_attempted
                        base_wins += rstats_local.battles_won
                        base_losses += rstats_local.battles_lost
                        snapshot.total_battles = base_battles
                        snapshot.total_wins = base_wins
                        snapshot.total_losses = base_losses
                        if rstats_local.last_tickets is not None:
                            snapshot.realm_tickets = (
                                f"{rstats_local.last_tickets[0]}/"
                                f"{rstats_local.last_tickets[1]}"
                            )
                        snapshot.current_scene = format_scene_name(
                            rstats_local.stopped_scene
                        )
                        if rstats_local.stop_reason is not None:
                            snapshot.last_stop_reason = format_stop_reason(
                                rstats_local.stop_reason.value
                            )
                        self._emit_snapshot(snapshot)
                        return rstats_local

                    def _script_run_equip_souls(
                        equip_cfg: EquipSoulsConfig,
                    ) -> EquipSoulsStats:
                        nonlocal active_runner
                        target_label = (
                            f"{equip_cfg.group_name}/{equip_cfg.team_name}"
                            if equip_cfg.group_name.strip()
                            else equip_cfg.team_name
                        )
                        snapshot.progress_text = (
                            f"[{task.config.name}] 装备御魂({target_label})"
                        )
                        self._emit_snapshot(snapshot)
                        runner = self._equip_souls_factory(
                            bot, equip_cfg, sleep_fn=_live_sleep
                        )
                        active_runner = runner
                        try:
                            estats_local: EquipSoulsStats = runner.run()
                        finally:
                            active_runner = None
                        snapshot.current_scene = format_scene_name(
                            estats_local.stopped_scene
                        )
                        if estats_local.stop_reason is not None:
                            snapshot.last_stop_reason = format_stop_reason(
                                estats_local.stop_reason.value
                            )
                        self._emit_snapshot(snapshot)
                        return estats_local

                    def _script_run_soul_zone(
                        soul_cfg: SoulZoneConfig,
                    ) -> SoulZoneStats:
                        nonlocal active_runner, base_battles, base_losses, base_stamina
                        cur_scene, _ = bot.detect_current_scene()
                        if cur_scene == Scene.TITLE_SCREEN:
                            _navigate_with_control(
                                bot, Scene.COURTYARD, self.controller
                            )
                            cur_scene = Scene.COURTYARD
                        if cur_scene not in (Scene.SOUL_ZONE, Scene.SOUL_ZONE_DETAIL):
                            _navigate_with_control(
                                bot, Scene.SOUL_ZONE, self.controller
                            )
                        snapshot.progress_text = (
                            f"[{task.config.name}] 御魂({soul_cfg.dungeon.label}·{soul_cfg.resolved_stage})"
                        )
                        self._emit_snapshot(snapshot)
                        runner = self._soul_zone_factory(
                            bot, soul_cfg, sleep_fn=_live_sleep
                        )
                        active_runner = runner
                        try:
                            sstats_local: SoulZoneStats = runner.run()
                        finally:
                            active_runner = None
                        base_battles += sstats_local.battles_completed
                        base_losses += sstats_local.battles_lost
                        base_stamina += sstats_local.stamina_consumed
                        snapshot.total_battles = base_battles
                        snapshot.total_losses = base_losses
                        snapshot.stamina_consumed = base_stamina
                        if sstats_local.last_stamina is not None:
                            snapshot.current_stamina = sstats_local.last_stamina
                        snapshot.current_scene = format_scene_name(
                            sstats_local.stopped_scene
                        )
                        if sstats_local.stop_reason is not None:
                            snapshot.last_stop_reason = format_stop_reason(
                                sstats_local.stop_reason.value
                            )
                        self._emit_snapshot(snapshot)
                        return sstats_local

                    def _script_return_courtyard() -> None:
                        _navigate_with_control(
                            bot, Scene.COURTYARD, self.controller
                        )

                    interp = ScriptInterpreter(
                        run_exploration=_script_run_explore,
                        run_realm_raid=_script_run_realm,
                        run_soul_zone=_script_run_soul_zone,
                        run_equip_souls=_script_run_equip_souls,
                        return_courtyard=_script_return_courtyard,
                        sleep_fn=_live_sleep,
                        checkpoint_fn=self.controller.checkpoint,
                    )
                    script_state: ScriptState = interp.execute(task.config.code)
                    task.result_summary = (
                        f"战{script_state.total_battles}/"
                        f"胜{script_state.total_wins}/"
                        f"体-{script_state.stamina_consumed}"
                    )

                task.status = TaskStatus.COMPLETED
                snapshot.completed_tasks += 1
                self._emit_task(idx, task)
                snapshot.progress_text = (
                    f"已完成 {task.task_type.label}（{task.result_summary}）"
                )
                self._emit_snapshot(snapshot)

            if self._return_to_courtyard:
                self.controller.checkpoint()
                snapshot.progress_text = "正在返回庭院..."
                self._emit_snapshot(snapshot)
                _navigate_with_control(bot, Scene.COURTYARD, self.controller)
                snapshot.current_scene = format_scene_name(Scene.COURTYARD)

            snapshot.finished_at = time.monotonic()
            snapshot.run_state = RunState.IDLE
            snapshot.progress_text = f"全部 {len(tasks)} 个任务已执行完成"
            logger.info(
                "队列执行完成：共完成 %d/%d 个任务",
                snapshot.completed_tasks,
                len(tasks),
            )
            self._emit_snapshot(snapshot)
            return snapshot

        except ExecutionStopped:
            logger.info("收到停止信号，任务队列已安全停止")
            _sync_live_stats()
            for idx, task in enumerate(tasks):
                if task.status in (TaskStatus.RUNNING, TaskStatus.PAUSED):
                    task.status = TaskStatus.STOPPED
                    self._emit_task(idx, task)
            snapshot.finished_at = time.monotonic()
            snapshot.run_state = RunState.IDLE
            snapshot.progress_text = "已手动停止"
            snapshot.last_stop_reason = format_stop_reason("user_stopped")
            self._emit_snapshot(snapshot)
            return snapshot

        except Exception as exc:
            logger.exception("任务队列执行异常: %s", exc)
            _sync_live_stats()
            for idx, task in enumerate(tasks):
                if task.status in (TaskStatus.RUNNING, TaskStatus.PAUSED):
                    task.status = TaskStatus.FAILED
                    task.result_summary = str(exc)
                    self._emit_task(idx, task)
            snapshot.finished_at = time.monotonic()
            snapshot.run_state = RunState.IDLE
            snapshot.progress_text = f"运行异常: {exc}"
            snapshot.last_stop_reason = format_stop_reason(
                f"error:{type(exc).__name__}"
            )
            self._emit_snapshot(snapshot)
            return snapshot


def build_default_exploration_config(
    *,
    difficulty: Literal["困难", "普通"] = "困难",
    max_chapters: int = 2,
    target_buffs: Optional[tuple[MonsterBuff, ...]] = None,
    stop_on_realm_tickets_full: bool = True,
    max_stamina_consume: Optional[int] = None,
    buff_match_mode: Literal["any", "all"] = "any",
    chapter_entry_point: Optional[Point] = Point(1450, 680),
    max_battles: int = 0,
    min_stamina: int = 3,
    repeat_chapter: bool = True,
    exit_when_no_target_monsters: bool = True,
    action_retries: int = 4,
    scene_wait_timeout: float = 30.0,
    preset_team: str = "",
) -> ExplorationConfig:
    """构造 TUI 探索任务配置。"""
    return ExplorationConfig(
        difficulty=difficulty,
        repeat_chapter=repeat_chapter,
        chapter_entry_point=chapter_entry_point,
        max_chapters=max_chapters,
        max_battles=max_battles,
        max_stamina_consume=max_stamina_consume,
        min_stamina=min_stamina,
        stop_on_realm_tickets_full=stop_on_realm_tickets_full,
        target_buffs=target_buffs or None,
        buff_match_mode=buff_match_mode,
        exit_when_no_target_monsters=exit_when_no_target_monsters,
        action_retries=action_retries,
        enter_timeout=scene_wait_timeout,
        scene_wait_timeout=scene_wait_timeout,
        preset_team=preset_team.strip(),
    )


def build_default_realm_config(
    *,
    max_rounds: int = 0,
    max_attempts_per_target: int = 2,
    refresh_on_target_failed: bool = True,
    min_tickets: int = 1,
    max_battles: int = 0,
    auto_refresh: bool = True,
    skip_failed_targets: bool = True,
    action_retries: int = 4,
    attack_popup_timeout: float = 12.0,
    scene_wait_timeout: float = 30.0,
    preset_team: str = "",
) -> RealmRaidConfig:
    """构造 TUI 结界突破任务配置。"""
    return RealmRaidConfig(
        max_battles=max_battles,
        max_rounds=max_rounds,
        min_tickets=min_tickets,
        auto_refresh=auto_refresh,
        max_attempts_per_target=max_attempts_per_target,
        refresh_on_target_failed=refresh_on_target_failed,
        skip_failed_targets=skip_failed_targets,
        action_retries=action_retries,
        attack_popup_timeout=attack_popup_timeout,
        scene_wait_timeout=scene_wait_timeout,
        preset_team=preset_team.strip(),
    )


def build_default_equip_souls_config(
    *,
    team_name: str = "",
    group_name: str = "",
    return_after_equip: bool = True,
    max_group_scrolls: int = 4,
    max_team_scrolls: int = 6,
    action_retries: int = 3,
    scene_wait_timeout: float = 15.0,
) -> EquipSoulsConfig:
    """构造 TUI 装备御魂任务配置。"""
    return EquipSoulsConfig(
        team_name=team_name.strip(),
        group_name=group_name.strip(),
        return_after_equip=return_after_equip,
        max_group_scrolls=max_group_scrolls,
        max_team_scrolls=max_team_scrolls,
        action_retries=action_retries,
        scene_wait_timeout=scene_wait_timeout,
    )


def build_default_soul_zone_config(
    *,
    dungeon: Union[SoulDungeon, str] = SoulDungeon.OROCHI,
    stage: str = "",
    max_battles: int = 20,
    max_stamina_consume: Optional[int] = None,
    min_stamina: int = 12,
    stop_on_storage_full: bool = True,
    ensure_team_locked: bool = True,
    ensure_auto_battle: bool = True,
    max_stage_scrolls: int = 5,
    action_retries: int = 4,
    scene_wait_timeout: float = 25.0,
    preset_team: str = "",
) -> SoulZoneConfig:
    """构造 TUI 御魂副本任务配置。"""
    parsed_dungeon = normalize_soul_dungeon(dungeon)
    resolved_stage = stage.strip() or parsed_dungeon.default_stage
    return SoulZoneConfig(
        dungeon=parsed_dungeon,
        stage=resolved_stage,
        max_battles=max(0, max_battles),
        max_stamina_consume=max_stamina_consume,
        min_stamina=max(0, min_stamina),
        stop_on_storage_full=stop_on_storage_full,
        ensure_team_locked=ensure_team_locked,
        ensure_auto_battle=ensure_auto_battle,
        max_stage_scrolls=max(0, max_stage_scrolls),
        action_retries=max(1, action_retries),
        scene_wait_timeout=max(1.0, scene_wait_timeout),
        preset_team=preset_team.strip(),
    )
