"""TUI 任务编排、暂停/恢复控制与实时状态快照引擎（与界面层解耦，便于单元测试）。"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
import enum
import inspect
import logging
import threading
import time
import traceback
from typing import Any, Callable, Literal, Optional, Union
import uuid

from onmyoji.bot import Bot
from onmyoji.debug_recorder import ABNORMAL_STOP_REASONS, DebugFlightRecorder
from onmyoji.device import (
    ensure_game_running,
    launch_game_app,
    shutdown_emulator,
    stop_game_app,
)
from onmyoji.dsl import (
    ScriptInterpreter,
    ScriptState,
    config_to_dsl_call,
    load_builtin_script,
)
from onmyoji.exceptions import TargetNotNavigatedError
from onmyoji.humanizer import (
    CircuitBreakerTrippedError,
    DailyLimitReachedError,
    HumanBehaviorGuard,
    perturb_independent_tasks,
    pick_intro_skip_click_zone,
)
from onmyoji.scheduler import (
    AutoScheduleManager,
    ScheduleProfile,
    normalize_schedule_profile,
)
from onmyoji.trajectory import ClickSample, sample_click
from onmyoji.logger import DEFAULT_DATE_FORMAT, DEFAULT_FORMAT, get_logger
import numpy as np

from onmyoji.tasks.exploration import DEFAULT_BATTLE_TIMING_CACHE
from onmyoji.tasks import (
    AwakeningDungeon,
    AwakeningZoneConfig,
    AwakeningZoneRunner,
    AwakeningZoneStats,
    BonusInput,
    BonusManager,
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
    SecretZoneConfig,
    SecretZoneRunner,
    SecretZoneStats,
    ShikigamiChallengeConfig,
    ShikigamiChallengeRunner,
    ShikigamiChallengeStats,
    SoulDungeon,
    SoulZoneConfig,
    SoulZoneRunner,
    SoulZoneStats,
    WantedQuestsConfig,
    WantedQuestsRunner,
    WantedQuestsStats,
    format_bonuses,
    normalize_awakening_dungeon,
    normalize_bonuses,
    normalize_soul_dungeon,
    probe_resource_group,
)
from onmyoji.types.scene import Scene
from onmyoji.types.types import Point, Size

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
    Scene.AWAKENING_ZONE_DETAIL: "觉醒详情",
    Scene.SECRET_ZONE: "秘闻",
    Scene.SECRET_ZONE_DETAIL: "秘闻详情",
    Scene.SHIKIGAMI_CHALLENGE: "式神挑战",
    Scene.WANTED_QUESTS: "悬赏封印",
    Scene.WANTED_QUESTS_DETAIL: "悬赏详情",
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
    "insufficient_tickets": "券数不足",
    "tickets_consumed_limit": "达券耗上限",
    "battle_defeat": "战败停止",
    "zone_not_found": "未找到秘闻",
    "shikigami_not_found": "未找到式神",
    "all_completed": "全部完成",
    "no_supported_source": "无可用单人出处",
    "max_bounties_reached": "达悬赏上限",
    "storage_full": "御魂满仓",
    "stage_not_found": "未找到层数",
    "failed_to_enter_detail": "进详情失败",
    "circuit_breaker_tripped": "连击熔断停止",
    "daily_limit_reached": "达每日上限",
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


class StaminaRateEstimator:
    """综合耗体速率预估器：将探索/御魂的实际耗体速度与突破/业原火/切御魂等额外任务耗时统一建模。

    采用“先验预估 + 大偏差自适应修正”策略：
    - 启动初期即按脚本/队列包含的额外任务（如结界突破、业原火、切御魂）计入先验耗时；
    - 只有当实测数据（如每张突破券实际耗时、每体力掉券率、其他任务占比）与当前预估偏差超过 20% 时才平滑修正。
    """

    DEFAULT_TICKETS_PER_STAMINA: float = 1.0 / 9.0  # 探索约每耗 9 体力掉 1 张突破券
    DEFAULT_RAID_SEC_PER_TICKET: float = 20.0       # 单场结界突破（含加载/刷新/导航）约 20s
    DEFAULT_SOUGENBI_OVERHEAD_PER_STAMINA: float = 0.35
    DEFAULT_EQUIP_OVERHEAD_PER_STAMINA: float = 0.12
    DEVIATION_THRESHOLD: float = 0.20

    def __init__(
        self,
        *,
        has_raid: bool = False,
        has_sougenbi: bool = False,
        has_equip: bool = False,
    ) -> None:
        self.has_raid: bool = has_raid
        self.has_sougenbi: bool = has_sougenbi
        self.has_equip: bool = has_equip

        self.est_tickets_per_stamina: float = self.DEFAULT_TICKETS_PER_STAMINA
        self.est_raid_sec_per_ticket: float = self.DEFAULT_RAID_SEC_PER_TICKET
        self.est_other_sec_per_stamina: float = (
            (self.DEFAULT_SOUGENBI_OVERHEAD_PER_STAMINA if has_sougenbi else 0.0)
            + (self.DEFAULT_EQUIP_OVERHEAD_PER_STAMINA if has_equip else 0.0)
        )

        self.active_seconds: float = 0.0
        self.active_stamina: int = 0
        self.explore_stamina: int = 0
        self.explore_tickets_gained: int = 0
        self.raid_seconds: float = 0.0
        self.raid_battles: int = 0
        self.other_overhead_seconds: float = 0.0

        self._seg_kind: Optional[str] = None
        self._seg_start: Optional[float] = None

    def configure_workload(
        self,
        *,
        has_raid: bool = False,
        has_sougenbi: bool = False,
        has_equip: bool = False,
    ) -> None:
        if has_raid:
            self.has_raid = True
        if has_sougenbi and not self.has_sougenbi:
            self.has_sougenbi = True
            self.est_other_sec_per_stamina += self.DEFAULT_SOUGENBI_OVERHEAD_PER_STAMINA
        if has_equip and not self.has_equip:
            self.has_equip = True
            self.est_other_sec_per_stamina += self.DEFAULT_EQUIP_OVERHEAD_PER_STAMINA

    @staticmethod
    def _maybe_correct(
        current: float, observed: float, threshold: float = 0.20
    ) -> float:
        if observed <= 0:
            return current
        if current <= 0:
            return observed
        if abs(observed - current) / current > threshold:
            return 0.5 * current + 0.5 * observed
        return current

    def begin_segment(
        self,
        kind: Literal["explore", "soul_stamina", "raid", "other"],
        now: float,
    ) -> None:
        self._seg_kind = kind
        self._seg_start = float(now)
        if kind == "raid":
            self.has_raid = True

    def end_segment(
        self,
        now: float,
        *,
        stamina_delta: int = 0,
        tickets_gained: int = 0,
        raid_battles: int = 0,
    ) -> None:
        if self._seg_kind is None or self._seg_start is None:
            return
        dur = max(0.0, float(now) - self._seg_start)
        kind = self._seg_kind
        self._seg_kind = None
        self._seg_start = None

        if kind in ("explore", "soul_stamina"):
            self.active_seconds += dur
            self.active_stamina += max(0, int(stamina_delta))
            if kind == "explore":
                self.explore_stamina += max(0, int(stamina_delta))
                self.explore_tickets_gained += max(0, int(tickets_gained))
                if self.explore_stamina >= 30 and self.explore_tickets_gained >= 3:
                    obs_tps = self.explore_tickets_gained / self.explore_stamina
                    self.est_tickets_per_stamina = self._maybe_correct(
                        self.est_tickets_per_stamina,
                        obs_tps,
                        self.DEVIATION_THRESHOLD,
                    )
        elif kind == "raid":
            self.raid_seconds += dur
            self.raid_battles += max(0, int(raid_battles))
            if self.raid_battles >= 3 and self.raid_seconds > 0:
                obs_spt = self.raid_seconds / self.raid_battles
                self.est_raid_sec_per_ticket = self._maybe_correct(
                    self.est_raid_sec_per_ticket,
                    obs_spt,
                    self.DEVIATION_THRESHOLD,
                )
        else:
            self.other_overhead_seconds += dur
            if self.active_stamina >= 30 and self.other_overhead_seconds > 0:
                obs_other = self.other_overhead_seconds / self.active_stamina
                self.est_other_sec_per_stamina = self._maybe_correct(
                    self.est_other_sec_per_stamina,
                    obs_other,
                    self.DEVIATION_THRESHOLD,
                )

    def estimate_sec_per_stamina(
        self,
        *,
        live_stamina_delta: int = 0,
        now: Optional[float] = None,
    ) -> Optional[float]:
        eff_active_stamina = self.active_stamina
        eff_active_seconds = self.active_seconds
        if (
            self._seg_kind in ("explore", "soul_stamina")
            and self._seg_start is not None
            and now is not None
        ):
            eff_active_stamina += max(0, int(live_stamina_delta))
            eff_active_seconds += max(0.0, float(now) - self._seg_start)

        if eff_active_stamina <= 0 or eff_active_seconds <= 0:
            return None

        active_rate = eff_active_seconds / eff_active_stamina
        raid_overhead = (
            self.est_tickets_per_stamina * self.est_raid_sec_per_ticket
            if self.has_raid
            else 0.0
        )
        other_overhead = self.est_other_sec_per_stamina
        return active_rate + raid_overhead + other_overhead


def _detect_workload_overhead_flags(
    tasks: list[QueuedTask],
) -> tuple[bool, bool, bool]:
    """扫描队列与自定义脚本源码，预判是否包含结界突破、业原火或切换御魂等额外耗时任务。"""
    has_raid = False
    has_sougenbi = False
    has_equip = False
    for t in tasks:
        if t.task_type is TaskType.REALM_RAID:
            has_raid = True
        elif t.task_type is TaskType.EQUIP_SOULS:
            has_equip = True
        elif isinstance(t.config, SoulZoneConfig) and t.config.dungeon is SoulDungeon.SOUGENBI:
            has_sougenbi = True
        elif isinstance(t.config, CustomScriptConfig):
            low = t.config.code.lower()
            if "raid" in low or "realm_raid" in low:
                has_raid = True
            if "sougenbi" in low or "业原火" in t.config.code:
                has_sougenbi = True
            if "equip_souls" in low or "equip " in low:
                has_equip = True
    return has_raid, has_sougenbi, has_equip


def format_stamina_eta(
    stamina_consumed: int,
    elapsed_seconds: float,
    *,
    sec_per_stamina: Optional[float] = None,
    daily_active_hours: Optional[float] = None,
) -> str:
    """按综合速率预估消耗 1000 / 10000 体力所需小时数。

    - `1k` 为活跃期短时预估（不计入离线占空比）。
    - `1w` 当提供 `daily_active_hours` (0 < h < 24) 时，按 24h 节律占空比折算自然日历耗时。
    """
    if sec_per_stamina is not None and sec_per_stamina > 0:
        hours_per_stamina = sec_per_stamina / 3600.0
    else:
        if stamina_consumed <= 0 or elapsed_seconds <= 0:
            return "—"
        hours_per_stamina = (elapsed_seconds / 3600.0) / stamina_consumed
    hours_1k = hours_per_stamina * 1000.0
    hours_1w = hours_per_stamina * 10000.0
    if daily_active_hours is not None and 0.0 < daily_active_hours < 24.0:
        hours_1w *= 24.0 / daily_active_hours
    return f"1k:{hours_1k:.1f}h/1w:{hours_1w:.1f}h"


class TaskType(enum.Enum):
    EXPLORATION = "exploration"
    REALM_RAID = "realm_raid"
    SOUL_ZONE = "soul_zone"
    AWAKENING_ZONE = "awakening_zone"
    SECRET_ZONE = "secret_zone"
    SHIKIGAMI_CHALLENGE = "shikigami_challenge"
    WANTED_QUESTS = "wanted_quests"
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
        if self is TaskType.AWAKENING_ZONE:
            return "觉醒材料"
        if self is TaskType.SECRET_ZONE:
            return "秘闻副本"
        if self is TaskType.SHIKIGAMI_CHALLENGE:
            return "式神挑战"
        if self is TaskType.WANTED_QUESTS:
            return "悬赏封印"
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
        AwakeningZoneConfig,
        SecretZoneConfig,
        ShikigamiChallengeConfig,
        WantedQuestsConfig,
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
            if cfg.bonuses:
                parts.append(f"加成:{format_bonuses(cfg.bonuses)}")
            if not cfg.ensure_team_locked:
                parts.append("不锁阵容")
            return " · ".join(parts)
        if isinstance(self.config, AwakeningZoneConfig):
            cfg = self.config
            parts = [f"{cfg.dungeon.label}·{cfg.resolved_stage}"]
            parts.append(f"{cfg.max_battles}场" if cfg.max_battles > 0 else "无限场")
            if cfg.max_stamina_consume:
                parts.append(f"体力≤{cfg.max_stamina_consume}")
            if cfg.preset_team.strip():
                parts.append(f"阵容:{cfg.preset_team.strip()}")
            if cfg.bonuses:
                parts.append(f"加成:{format_bonuses(cfg.bonuses)}")
            if not cfg.ensure_team_locked:
                parts.append("不锁阵容")
            return " · ".join(parts)
        if isinstance(self.config, SecretZoneConfig):
            cfg = self.config
            zone_desc = cfg.zone_name.strip() or "每周百战/竞速"
            stage_desc = f"·{cfg.resolved_stage}" if cfg.resolved_stage else ""
            parts = [f"{zone_desc}{stage_desc}"]
            parts.append(f"{cfg.max_battles}场" if cfg.max_battles > 0 else "无限场")
            if cfg.max_stamina_consume:
                parts.append(f"体力≤{cfg.max_stamina_consume}")
            if cfg.preset_team.strip():
                parts.append(f"阵容:{cfg.preset_team.strip()}")
            return " · ".join(parts)
        if isinstance(self.config, ShikigamiChallengeConfig):
            cfg = self.config
            tgt = cfg.shikigami_name.strip() or cfg.chapter_name.strip() or "当前式神"
            parts = [tgt, f"{cfg.max_battles}场" if cfg.max_battles > 0 else "无限场"]
            if cfg.preset_team.strip():
                parts.append(f"阵容:{cfg.preset_team.strip()}")
            return " · ".join(parts)
        if isinstance(self.config, WantedQuestsConfig):
            cfg = self.config
            parts = [f"最多{cfg.max_bounties}个"]
            if cfg.skip_demon_seal:
                parts.append("跳妖气")
            if not cfg.allow_challenge_ticket:
                parts.append("不用挑战券")
            if cfg.preset_team.strip():
                parts.append(f"阵容:{cfg.preset_team.strip()}")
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
            if cfg.bonuses:
                parts.append(f"加成:{format_bonuses(cfg.bonuses)}")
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
        if cfg.bonuses:
            parts.append(f"加成:{format_bonuses(cfg.bonuses)}")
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
    estimated_sec_per_stamina: Optional[float] = None
    realm_tickets: str = "—"
    attention_state: str = "专注"
    schedule_profile: str = "自动"
    schedule_daily_active_hours: Optional[float] = None


class ExecutionController:
    """线程安全的运行/暂停/停止协作控制器。"""

    def __init__(self) -> None:
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._state_lock = threading.Lock()
        self._on_pause_duration: Optional[Callable[[float], None]] = None

    def set_on_pause_duration(
        self, callback: Optional[Callable[[float], None]]
    ) -> None:
        self._on_pause_duration = callback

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
        if self._pause_event.is_set() and not self._stop_event.is_set():
            paused_at = time.monotonic()
            while self._pause_event.is_set() and not self._stop_event.is_set():
                time.sleep(0.1)
            paused_dur = max(0.0, time.monotonic() - paused_at)
            if self._on_pause_duration is not None and paused_dur > 0:
                self._on_pause_duration(paused_dur)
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


class _LiveControllerProxy:
    """透明代理 Controller：叠加 Session Bias、记录黑匣子、接入连击熔断与独立结算不耐烦连点。"""

    def __init__(
        self,
        controller: Any,
        recorder: Optional[DebugFlightRecorder] = None,
        *,
        human_guard: Optional[HumanBehaviorGuard] = None,
        get_active_target: Optional[Callable[[], Optional[str]]] = None,
        get_current_scene: Optional[Callable[[], Scene]] = None,
        consume_visual_reaction: Optional[Callable[[], float]] = None,
        on_circuit_breaker: Optional[Callable[[str, int], None]] = None,
        sleep_fn: Optional[Callable[[float], None]] = None,
        raw_sleep_fn: Optional[Callable[[float], None]] = None,
    ) -> None:
        self._controller = controller
        self._recorder = recorder
        self._human_guard = human_guard
        self._get_active_target = get_active_target
        self._get_current_scene = get_current_scene
        self._consume_visual_reaction = consume_visual_reaction
        self._on_circuit_breaker = on_circuit_breaker
        self._sleep = sleep_fn or time.sleep
        self._raw_sleep = raw_sleep_fn or sleep_fn or time.sleep

    def _apply_bias_and_clamp(
        self, point: Point, size: Size
    ) -> tuple[Point, Size]:
        if self._human_guard is None:
            return point, size
        biased = self._human_guard.apply_session_bias(point, size)
        half_w = max(0, int(size.width) // 2)
        half_h = max(0, int(size.height) // 2)
        rem_w = max(0, (half_w - abs(biased.x - point.x)) * 2)
        rem_h = max(0, (half_h - abs(biased.y - point.y)) * 2)
        return biased, Size(height=rem_h, width=rem_w)

    def rage_click(
        self,
        safe_center: Point,
        safe_area: Size,
        *args: Any,
        **kwargs: Any,
    ) -> Point:
        return self._execute_settlement_rage_click(
            safe_center, safe_area, *args, **kwargs
        )

    def _execute_settlement_rage_click(
        self,
        safe_center: Point,
        safe_area: Size,
        *args: Any,
        **kwargs: Any,
    ) -> Point:
        """执行独立的结算不耐烦连点（Rage Click / Multi-Tap）动作。

        - 不走 `scale_delay()` 与视觉反应延迟，连点间隔使用 `_raw_sleep` 开环执行；
        - 单次按压覆盖为 35~65ms，以第 1 次实际落点为圆心做 2~6px 小团簇漂移并严格 Clamp；
        - 整套 2~4 连点在 `ClickCircuitBreaker` 中只计为 1 次逻辑点击。
        """
        assert self._human_guard is not None
        call_point, call_size = self._apply_bias_and_clamp(safe_center, safe_area)
        has_tap_sample = hasattr(self._controller, "tap_sample")

        if has_tap_sample:
            base_sample = sample_click(call_point, call_size, rng=self._human_guard._rng)
            plan = self._human_guard.build_rage_click_plan(
                anchor_point=base_sample.down_point,
                safe_center=safe_center,
                safe_area=safe_area,
            )
            first_sample = ClickSample(
                down_point=plan.anchor_point,
                up_point=base_sample.up_point,
                press_duration_ms=plan.first_press_duration_ms,
            )
            first_res = self._controller.tap_sample(first_sample, post_delay=False)
            first_pt = (
                first_res
                if hasattr(first_res, "x") and hasattr(first_res, "y")
                else plan.anchor_point
            )
        else:
            first_res = self._controller.click(call_point, call_size, *args, **kwargs)
            first_pt = (
                first_res
                if hasattr(first_res, "x") and hasattr(first_res, "y")
                else call_point
            )
            plan = self._human_guard.build_rage_click_plan(
                anchor_point=Point(int(first_pt.x), int(first_pt.y)),
                safe_center=safe_center,
                safe_area=safe_area,
            )

        for tap in plan.extra_taps:
            self._raw_sleep(tap.delay_before_ms / 1000.0)
            if has_tap_sample:
                self._controller.tap_sample(
                    ClickSample(
                        down_point=tap.down_point,
                        up_point=tap.up_point,
                        press_duration_ms=tap.press_duration_ms,
                    ),
                    post_delay=False,
                )
            else:
                self._controller.click(
                    tap.down_point, Size(height=0, width=0), *args, **kwargs
                )

        x = int(first_pt.x)
        y = int(first_pt.y)
        if self._recorder is not None:
            self._recorder.record_event(
                "rage_click",
                f"({x}, {y}) x{plan.total_taps}",
                x=x,
                y=y,
                taps=plan.total_taps,
            )

        cb_res = self._human_guard.circuit_breaker.record_click(
            target=None,
            x=x,
            y=y,
            timestamp=self._human_guard._now(),
        )
        if cb_res.tripped and self._on_circuit_breaker is not None:
            self._on_circuit_breaker(cb_res.reason, cb_res.consecutive_count)
        return Point(x, y)

    def click(self, point: Any, size: Any = None, *args: Any, **kwargs: Any) -> Any:
        target_name = (
            self._get_active_target() if self._get_active_target is not None else None
        )
        cur_scene = (
            self._get_current_scene() if self._get_current_scene is not None else None
        )
        if (
            self._human_guard is not None
            and isinstance(point, Point)
            and isinstance(size, Size)
            and target_name is None
            and cur_scene in (Scene.UNKNOWN, Scene.BATTLE_RUNNING)
            and self._human_guard.should_trigger_settlement_rage_click(point, size)
        ):
            return self._execute_settlement_rage_click(point, size, *args, **kwargs)

        if self._consume_visual_reaction is not None:
            reaction = self._consume_visual_reaction()
            if reaction > 0.0:
                self._sleep(reaction)
        call_point = point
        call_size = size
        if isinstance(point, Point) and isinstance(size, Size) and self._human_guard is not None:
            if (
                self._human_guard.should_trigger_safe_misclick()
                and size.width >= 30
                and size.height >= 20
            ):
                edge_x = point.x + (size.width // 2)
                edge_y = point.y + (size.height // 2)
                self._controller.click(Point(edge_x, edge_y), Size(height=6, width=6))
                self._sleep(self._human_guard._rng.uniform(0.25, 0.45))
            call_point, call_size = self._apply_bias_and_clamp(point, size)

        res = (
            self._controller.click(call_point, call_size, *args, **kwargs)
            if call_size is not None
            else self._controller.click(call_point, *args, **kwargs)
        )
        pt = res if hasattr(res, "x") and hasattr(res, "y") else call_point
        x = getattr(pt, "x", None)
        y = getattr(pt, "y", None)
        if self._recorder is not None:
            self._recorder.record_event("click", f"({x}, {y})", x=x, y=y)

        if self._human_guard is not None and x is not None and y is not None:
            cb_res = self._human_guard.circuit_breaker.record_click(
                target=target_name,
                x=int(x),
                y=int(y),
                timestamp=self._human_guard._now(),
            )
            if cb_res.tripped and self._on_circuit_breaker is not None:
                self._on_circuit_breaker(cb_res.reason, cb_res.consecutive_count)
        return res

    def swipe(self, *args: Any, **kwargs: Any) -> Any:
        if self._recorder is not None:
            self._recorder.record_event("swipe", str(args[:2]))
        return self._controller.swipe(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._controller, name)


class _LiveBotProxy:
    """透明代理 Bot：捕获场景识别/导航、注入首次视觉反应延迟并联动熔断器。"""

    _PROXY_ATTRS = frozenset(
        {
            "_bot",
            "_on_scene",
            "_on_navigate",
            "_recorder",
            "_on_nav_error",
            "_human_guard",
            "_sleep_fn",
            "_raw_sleep_fn",
            "_on_circuit_breaker",
            "_active_target",
            "_current_scene",
            "_pending_visual_reaction",
        }
    )

    def __init__(
        self,
        bot: Bot,
        *,
        on_scene: Callable[[Scene, Any], None],
        on_navigate: Callable[[Scene], None],
        recorder: Optional[DebugFlightRecorder] = None,
        on_nav_error: Optional[Callable[[Scene, Exception], None]] = None,
        human_guard: Optional[HumanBehaviorGuard] = None,
        sleep_fn: Optional[Callable[[float], None]] = None,
        raw_sleep_fn: Optional[Callable[[float], None]] = None,
        on_circuit_breaker: Optional[Callable[[str, int], None]] = None,
    ) -> None:
        object.__setattr__(self, "_bot", bot)
        object.__setattr__(self, "_on_scene", on_scene)
        object.__setattr__(self, "_on_navigate", on_navigate)
        object.__setattr__(self, "_recorder", recorder)
        object.__setattr__(self, "_on_nav_error", on_nav_error)
        object.__setattr__(self, "_human_guard", human_guard)
        object.__setattr__(self, "_sleep_fn", sleep_fn)
        object.__setattr__(self, "_raw_sleep_fn", raw_sleep_fn)
        object.__setattr__(self, "_on_circuit_breaker", on_circuit_breaker)
        object.__setattr__(self, "_active_target", None)
        object.__setattr__(self, "_current_scene", Scene.UNKNOWN)
        object.__setattr__(self, "_pending_visual_reaction", 0.0)

    def _take_pending_visual_reaction(self) -> float:
        val = float(self._pending_visual_reaction)
        if val > 0.0:
            object.__setattr__(self, "_pending_visual_reaction", 0.0)
        return val

    def detect_current_scene(self) -> tuple[Scene, Any]:
        scene, screen = self._bot.detect_current_scene()
        object.__setattr__(self, "_current_scene", scene)
        if self._human_guard is not None:
            self._human_guard.circuit_breaker.notify_scene_changed(scene)
            reaction = self._human_guard.consume_visual_reaction_delay(scene)
            if reaction > 0.0:
                object.__setattr__(self, "_pending_visual_reaction", reaction)
        self._on_scene(scene, screen)
        return scene, screen

    def navigate_to(self, target: Scene) -> Any:
        self._on_navigate(target)
        try:
            res = self._bot.navigate_to(target)
        except Exception as exc:
            if self._on_nav_error is not None:
                self._on_nav_error(target, exc)
            raise
        object.__setattr__(self, "_current_scene", target)
        if self._human_guard is not None:
            self._human_guard.circuit_breaker.notify_scene_changed(target)
        self._on_scene(target, None)
        return res

    def click_scene_element(self, element: Any, *args: Any, **kwargs: Any) -> Any:
        prev_target = self._active_target
        target_name = getattr(element, "name", str(element))
        object.__setattr__(self, "_active_target", target_name)
        try:
            res = self._bot.click_scene_element(element, *args, **kwargs)
            if self._recorder is not None and hasattr(res, "x") and hasattr(res, "y"):
                self._recorder.record_event(
                    "click_element",
                    f"{target_name} ({res.x}, {res.y})",
                    x=res.x,
                    y=res.y,
                    element=target_name,
                )
            return res
        finally:
            object.__setattr__(self, "_active_target", prev_target)

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._bot, name)
        if (
            name == "controller"
            and attr is not None
            and (self._recorder is not None or self._human_guard is not None)
        ):
            return _LiveControllerProxy(
                attr,
                self._recorder,
                human_guard=self._human_guard,
                get_active_target=lambda: self._active_target,
                get_current_scene=lambda: self._current_scene,
                consume_visual_reaction=self._take_pending_visual_reaction,
                on_circuit_breaker=self._on_circuit_breaker,
                sleep_fn=self._sleep_fn,
                raw_sleep_fn=self._raw_sleep_fn,
            )
        return attr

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
    unknown_recover_after: float = 2.5,
    unknown_recover_interval: float = 2.5,
) -> None:
    """带暂停/停止检查、未知画面主动脱困与弱网重试的场景导航。"""
    for attempt in range(max(1, retries)):
        controller.checkpoint()
        now = time.monotonic()
        deadline = now + max(0.0, scene_wait_timeout)
        next_recover_at = now + max(0.0, unknown_recover_after)
        scene, _ = bot.detect_current_scene()
        if scene == Scene.BATTLE_DEFEAT and hasattr(bot, "dismiss_battle_defeat"):
            scene = bot.dismiss_battle_defeat()
        while scene == Scene.UNKNOWN and time.monotonic() < deadline:
            controller.sleep(0.4)
            scene, _ = bot.detect_current_scene()
            if scene == Scene.BATTLE_DEFEAT and hasattr(bot, "dismiss_battle_defeat"):
                scene = bot.dismiss_battle_defeat()
            if (
                scene == Scene.UNKNOWN
                and hasattr(bot, "recover_from_unknown_scene")
                and time.monotonic() >= next_recover_at
            ):
                logger.info("导航等待中持续处于未知/动画界面，尝试主动跳过或关闭弹窗...")
                scene = bot.recover_from_unknown_scene(max_steps=1, step_delay=0.0)
                if scene == Scene.BATTLE_DEFEAT and hasattr(bot, "dismiss_battle_defeat"):
                    scene = bot.dismiss_battle_defeat()
                next_recover_at = time.monotonic() + max(0.5, unknown_recover_interval)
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


def _supports_kwarg(factory: Any, kwarg_name: str) -> bool:
    """判断 Runner 工厂或构造函数是否支持指定关键字参数（兼容测试 Mock）。"""
    try:
        sig = inspect.signature(factory)
    except (TypeError, ValueError):
        return False
    if kwarg_name in sig.parameters:
        return True
    return any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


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
            Scene.AWAKENING_ZONE,
            Scene.AWAKENING_ZONE_DETAIL,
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
            Scene.AWAKENING_ZONE,
            Scene.AWAKENING_ZONE_DETAIL,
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
        awakening_zone_runner_factory=AwakeningZoneRunner,
        secret_zone_runner_factory=SecretZoneRunner,
        shikigami_challenge_runner_factory=ShikigamiChallengeRunner,
        wanted_quests_runner_factory=WantedQuestsRunner,
        equip_souls_runner_factory=EquipSoulsRunner,
        return_to_courtyard_on_finish: bool = False,
        human_guard: Optional[HumanBehaviorGuard] = None,
        mail_claimer: Optional[MailClaimer] = None,
        bonus_manager: Optional[BonusManager] = None,
        shutdown_emulator_fn: Optional[Callable[[Any], bool]] = None,
        debug_recorder: Optional[DebugFlightRecorder] = None,
        schedule_manager: Optional[AutoScheduleManager] = None,
        stop_game_app_fn: Optional[Callable[[Any], Optional[str]]] = None,
        launch_game_app_fn: Optional[Callable[..., Optional[str]]] = None,
        ensure_game_running_fn: Optional[Callable[..., Any]] = None,
        game_boot_timeout: float = 90.0,
        on_schedule_profile_changed: Optional[Callable[[ScheduleProfile], None]] = None,
    ) -> None:
        self._bot_factory = bot_factory
        self.controller = controller
        self._on_snapshot = on_snapshot
        self._on_task_update = on_task_update
        self._explore_factory = explore_runner_factory
        self._realm_factory = realm_runner_factory
        self._soul_zone_factory = soul_zone_runner_factory
        self._awakening_zone_factory = awakening_zone_runner_factory
        self._secret_zone_factory = secret_zone_runner_factory
        self._shikigami_challenge_factory = shikigami_challenge_runner_factory
        self._wanted_quests_factory = wanted_quests_runner_factory
        self._equip_souls_factory = equip_souls_runner_factory
        self._return_to_courtyard = return_to_courtyard_on_finish
        self._human_guard = human_guard if human_guard is not None else HumanBehaviorGuard()
        self._mail_claimer = mail_claimer if mail_claimer is not None else MailClaimer()
        self._bonus_manager = bonus_manager if bonus_manager is not None else BonusManager()
        self._shutdown_emulator_fn = (
            shutdown_emulator_fn if shutdown_emulator_fn is not None else shutdown_emulator
        )
        self._debug_recorder = debug_recorder
        self._schedule_manager = schedule_manager
        self._stop_game_app_fn = (
            stop_game_app_fn if stop_game_app_fn is not None else stop_game_app
        )
        self._launch_game_app_fn = (
            launch_game_app_fn if launch_game_app_fn is not None else launch_game_app
        )
        self._ensure_game_running_fn = (
            ensure_game_running_fn
            if ensure_game_running_fn is not None
            else ensure_game_running
        )
        self._game_boot_timeout = max(0.0, float(game_boot_timeout))
        self._on_schedule_profile_changed = on_schedule_profile_changed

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
        self._bonus_manager.reset()
        if self._schedule_manager is not None:
            self._human_guard.set_extra_fatigue_weight_fn(
                self._schedule_manager.get_fatigue_weight_boost
            )
            self._schedule_manager.reset_active_clock()
            snapshot.schedule_profile = self._schedule_manager.profile.label
            snapshot.schedule_daily_active_hours = (
                self._schedule_manager.expected_daily_active_hours
            )
            self._emit_snapshot(snapshot)
        base_battles = 0
        base_wins = 0
        base_losses = 0
        base_stamina = 0
        has_raid, has_sougenbi, has_equip = _detect_workload_overhead_flags(tasks)
        rate_estimator = StaminaRateEstimator(
            has_raid=has_raid,
            has_sougenbi=has_sougenbi,
            has_equip=has_equip,
        )
        active_runner: Any = None
        last_scene: Scene = Scene.UNKNOWN
        last_screen: Any = None
        in_mail_claim = False
        in_auto_offline = False
        emulator_shut_down = False
        raw_bot_ref: list[Any] = []
        current_task_ref: list[Optional[QueuedTask]] = [None]
        active_script_state_ref: list[Optional[ScriptState]] = [None]
        recorder = self._debug_recorder

        def _on_manual_pause_duration(paused_seconds: float) -> None:
            st = active_script_state_ref[0]
            if st is not None:
                st.add_excluded_seconds(paused_seconds)

        self.controller.set_on_pause_duration(_on_manual_pause_duration)

        def _debug_snapshot_dict() -> dict[str, Any]:
            return {
                "run_state": snapshot.run_state.value,
                "current_index": snapshot.current_index,
                "total_tasks": snapshot.total_tasks,
                "current_task_name": snapshot.current_task_name,
                "current_scene": snapshot.current_scene,
                "progress_text": snapshot.progress_text,
                "last_stop_reason": snapshot.last_stop_reason,
                "total_battles": snapshot.total_battles,
                "total_wins": snapshot.total_wins,
                "total_losses": snapshot.total_losses,
                "current_stamina": snapshot.current_stamina,
                "stamina_consumed": snapshot.stamina_consumed,
                "realm_tickets": snapshot.realm_tickets,
            }

        def _debug_task_dict() -> dict[str, Any]:
            t = current_task_ref[0]
            if t is None:
                return {}
            info: dict[str, Any] = {
                "task_type": t.task_type.value,
                "summary": t.config_summary(),
                "status": t.status.value,
            }
            if isinstance(t.config, CustomScriptConfig):
                info["script_name"] = t.config.name
                info["script_code"] = t.config.code
            return info

        if recorder is not None:
            recorder.reset()
            recorder.attach_logger()

        def _sync_live_stats() -> None:
            stats = getattr(active_runner, "stats", None)
            live_stamina_delta = 0
            if isinstance(stats, ExplorationStats):
                snapshot.total_battles = base_battles + stats.battles_completed
                snapshot.stamina_consumed = base_stamina + stats.stamina_consumed
                live_stamina_delta = stats.stamina_consumed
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
                live_stamina_delta = stats.stamina_consumed
                if stats.last_stamina is not None:
                    snapshot.current_stamina = stats.last_stamina
            elif isinstance(stats, AwakeningZoneStats):
                snapshot.total_battles = base_battles + stats.battles_completed
                snapshot.total_losses = base_losses + stats.battles_lost
                snapshot.stamina_consumed = base_stamina + stats.stamina_consumed
                live_stamina_delta = stats.stamina_consumed
                if stats.last_stamina is not None:
                    snapshot.current_stamina = stats.last_stamina
            elif isinstance(stats, SecretZoneStats):
                snapshot.total_battles = base_battles + stats.battles_completed
                snapshot.total_losses = base_losses + stats.battles_lost
                snapshot.stamina_consumed = base_stamina + stats.stamina_consumed
                live_stamina_delta = stats.stamina_consumed
                if stats.last_stamina is not None:
                    snapshot.current_stamina = stats.last_stamina
            elif isinstance(stats, ShikigamiChallengeStats):
                snapshot.total_battles = base_battles + stats.battles_completed
                snapshot.total_losses = base_losses + stats.battles_lost
            elif isinstance(stats, WantedQuestsStats):
                snapshot.total_battles = base_battles + stats.battles_completed
                snapshot.total_losses = base_losses + stats.battles_lost
                snapshot.stamina_consumed = base_stamina + stats.stamina_consumed
                live_stamina_delta = stats.stamina_consumed
            est_sps = rate_estimator.estimate_sec_per_stamina(
                live_stamina_delta=live_stamina_delta,
                now=time.monotonic(),
            )
            if est_sps is not None:
                snapshot.estimated_sec_per_stamina = est_sps
            snapshot.attention_state = self._human_guard.state_label
            if recorder is not None:
                recorder.record_progress(
                    snapshot.total_battles, snapshot.stamina_consumed
                )

        def _on_live_scene(scene: Scene, screen: Any = None) -> None:
            nonlocal last_scene, last_screen
            last_scene = scene
            last_screen = screen
            snapshot.current_scene = format_scene_name(scene)
            _sync_live_stats()
            self._emit_snapshot(snapshot)
            if recorder is not None:
                recorder.record_frame(scene.name, screen)
                recorder.check_stuck(
                    snapshot=_debug_snapshot_dict(),
                    task_info=_debug_task_dict(),
                )

        def _on_live_navigate(target: Scene) -> None:
            snapshot.progress_text = f"导航至 {format_scene_name(target)}..."
            _sync_live_stats()
            self._emit_snapshot(snapshot)
            if recorder is not None:
                recorder.record_event("navigate", f"-> {target.name}")

        def _on_live_nav_error(target: Scene, exc: Exception) -> None:
            if recorder is not None:
                recorder.record_event(
                    "nav_error", f"-> {target.name}: {type(exc).__name__}: {exc}"
                )
                recorder.dump_incident(
                    "nav_error",
                    detail=f"导航至 {target.name} 失败: {type(exc).__name__}: {exc}",
                    snapshot=_debug_snapshot_dict(),
                    task_info=_debug_task_dict(),
                )

        def _set_rest_status(msg: str) -> None:
            snapshot.progress_text = msg
            snapshot.attention_state = self._human_guard.state_label
            self._emit_snapshot(snapshot)

        def _on_circuit_breaker(reason: str, count: int) -> None:
            logger.warning("防卡死熔断触发：%s", reason)
            if recorder is not None:
                recorder.record_event("circuit_breaker", f"{reason} (count={count})")
            if self._human_guard.circuit_breaker.can_attempt_recovery():
                self._human_guard.circuit_breaker.mark_recovery_attempted()
                snapshot.progress_text = f"熔断恢复中：{reason}"
                self._emit_snapshot(snapshot)
                if raw_bot_ref:
                    rb = raw_bot_ref[0]
                    ctrl = getattr(rb, "controller", None)
                    if ctrl is not None and hasattr(ctrl, "close"):
                        try:
                            ctrl.close()
                        except Exception:
                            pass
                    try:
                        rb.detect_current_scene()
                    except Exception:
                        pass
                logger.warning("防卡死熔断：已完成 1 次通用恢复，继续观察")
                return
            logger.error("防卡死熔断：恢复后仍卡死（%s），安全停止任务", reason)
            if recorder is not None:
                recorder.dump_incident(
                    "circuit_breaker_tripped",
                    detail=reason,
                    snapshot=_debug_snapshot_dict(),
                    task_info=_debug_task_dict(),
                    force=True,
                )
            raise CircuitBreakerTrippedError(reason)

        live_bot_ref: list[Any] = []

        def _scaled_sleep(seconds: float) -> None:
            scaled = self._human_guard.scale_delay(seconds)
            self.controller.sleep(scaled)

        def _sync_schedule_snapshot() -> None:
            if self._schedule_manager is not None:
                snapshot.schedule_profile = self._schedule_manager.profile.label
                snapshot.schedule_daily_active_hours = (
                    self._schedule_manager.expected_daily_active_hours
                )

        def _wait_game_boot_and_skip_intro(active_bot: Any) -> Scene:
            """等待游戏加载至登录页/庭院；优先识别并关闭弹窗/跳过按钮，否则点击安全空白区跳过开场动画。"""
            boot_start = time.monotonic()
            boot_deadline = boot_start + self._game_boot_timeout
            boot_scene, boot_screen = active_bot.detect_current_scene()
            if boot_scene != Scene.UNKNOWN:
                return boot_scene

            next_tap_at = boot_start + self._human_guard.sample_intro_skip_initial_delay()
            while boot_scene == Scene.UNKNOWN and time.monotonic() < boot_deadline:
                self.controller.sleep(1.0)
                boot_scene, boot_screen = active_bot.detect_current_scene()
                if boot_scene != Scene.UNKNOWN:
                    break
                now = time.monotonic()
                if now < next_tap_at:
                    continue
                ctrl = getattr(active_bot, "controller", None)
                if ctrl is None or not hasattr(ctrl, "click"):
                    next_tap_at = now + self._human_guard.sample_intro_skip_retry_interval()
                    continue
                find_exit = getattr(active_bot, "_find_unknown_exit_button", None)
                matched_exit = (
                    find_exit(boot_screen)
                    if callable(find_exit) and boot_screen is not None
                    else None
                )
                if matched_exit is not None:
                    elem, center, area = matched_exit
                    snapshot.progress_text = "正在关闭开屏弹窗或跳过动画..."
                    self._emit_snapshot(snapshot)
                    logger.info("进游戏等待中检测到弹窗/跳过按钮 %s，点击关闭", elem.name)
                    ctrl.click(center, area)
                else:
                    skip_center, skip_area = pick_intro_skip_click_zone(self._human_guard._rng)
                    snapshot.progress_text = "正在跳过游戏启动动画..."
                    self._emit_snapshot(snapshot)
                    if (
                        self._human_guard.should_trigger_intro_skip_rage_click()
                        and hasattr(ctrl, "rage_click")
                    ):
                        logger.info("进游戏动画等待中，触发拟人不耐烦连点跳过")
                        ctrl.rage_click(skip_center, skip_area)
                    else:
                        logger.info("进游戏动画等待中，点击屏幕跳过")
                        ctrl.click(skip_center, skip_area)
                next_tap_at = time.monotonic() + self._human_guard.sample_intro_skip_retry_interval()
            return boot_scene

        def _maybe_auto_offline_rest() -> bool:
            nonlocal in_auto_offline
            if self._schedule_manager is None or in_auto_offline or emulator_shut_down:
                return False
            decision = self._schedule_manager.evaluate_rest()
            if not decision.should_rest:
                return False
            in_auto_offline = True
            prev_progress = snapshot.progress_text
            stopped_pkg: Optional[str] = None
            device: Any = None
            if active_script_state_ref[0] is not None:
                active_script_state_ref[0].begin_clock_pause()
            if recorder is not None:
                recorder.set_paused_tracking(True)
            try:
                logger.info(
                    "[自动托管] %s（静默时长 %.0fs）",
                    decision.reason,
                    decision.duration_seconds,
                )
                active_bot = live_bot_ref[0] if live_bot_ref else (raw_bot_ref[0] if raw_bot_ref else None)
                if active_bot is not None and self._bonus_manager.active_bonuses:
                    try:
                        cleanup_kwargs: dict[str, Any] = {}
                        if _supports_kwarg(self._bonus_manager.cleanup, "sleep_fn"):
                            cleanup_kwargs["sleep_fn"] = _scaled_sleep
                        self._bonus_manager.cleanup(active_bot, **cleanup_kwargs)
                    except Exception as exc:
                        logger.warning("[自动托管] 离线前关闭加成失败: %s", exc)
                if raw_bot_ref:
                    ctrl = getattr(raw_bot_ref[0], "controller", None)
                    if ctrl is not None and hasattr(ctrl, "close"):
                        try:
                            ctrl.close()
                        except Exception as exc:
                            logger.debug("[自动托管] 关闭输入通道失败: %s", exc)
                    device = getattr(ctrl, "device", None) or getattr(
                        getattr(raw_bot_ref[0], "capturer", None), "device", None
                    )
                try:
                    stopped_pkg = self._stop_game_app_fn(device)
                except Exception as exc:
                    logger.warning("[自动托管] 关闭游戏进程失败: %s", exc)

                snapshot.current_scene = (
                    "夜间休眠" if decision.kind == "nightly_sleep" else "已离线"
                )
                snapshot.progress_text = decision.quiet_status
                _sync_schedule_snapshot()
                self._emit_snapshot(snapshot)

                remaining = max(0.0, float(decision.duration_seconds))
                while remaining > 0.0:
                    step = min(1.0, remaining)
                    self.controller.sleep(step)
                    remaining -= step

                snapshot.progress_text = "正在重新启动游戏..."
                self._emit_snapshot(snapshot)
                try:
                    try:
                        self._launch_game_app_fn(device, stopped_pkg)
                    except TypeError:
                        self._launch_game_app_fn(device)
                except Exception as exc:
                    logger.warning("[自动托管] 拉起游戏进程失败: %s", exc)

                self._schedule_manager.mark_rest_completed(decision)
                self._human_guard.reset_after_offline()
                _sync_schedule_snapshot()
                if live_bot_ref:
                    try:
                        _wait_game_boot_and_skip_intro(live_bot_ref[0])
                        _navigate_with_control(
                            live_bot_ref[0], Scene.COURTYARD, self.controller
                        )
                    except Exception as exc:
                        logger.warning("[自动托管] 重新拉起后返回庭院失败: %s", exc)
                snapshot.progress_text = prev_progress
                snapshot.attention_state = self._human_guard.state_label
                self._emit_snapshot(snapshot)
                return True
            finally:
                if active_script_state_ref[0] is not None:
                    active_script_state_ref[0].end_clock_pause()
                if recorder is not None:
                    recorder.set_paused_tracking(False)
                in_auto_offline = False

        def _live_sleep(seconds: float) -> None:
            nonlocal in_mail_claim
            _sync_live_stats()
            self._emit_snapshot(snapshot)
            is_waiting = last_scene in (Scene.BATTLE_RUNNING, Scene.UNKNOWN)
            if is_waiting and 0.05 <= seconds <= 2.0:
                scaled = self._human_guard.next_poll_interval(
                    seconds, is_waiting_scene=True
                )
            else:
                scaled = self._human_guard.scale_delay(seconds)
            self.controller.sleep(scaled)
            if last_scene in self._SAFE_BREAK_SCENES:
                went_offline = _maybe_auto_offline_rest()
                if not went_offline:
                    prev_progress = snapshot.progress_text
                    if recorder is not None:
                        recorder.set_paused_tracking(True)
                    try:
                        rested = self._human_guard.maybe_take_break(
                            self.controller.sleep,
                            on_status=_set_rest_status,
                            is_safe_point=True,
                        )
                    finally:
                        if recorder is not None:
                            recorder.set_paused_tracking(False)
                    if rested > 0:
                        snapshot.progress_text = prev_progress
                        snapshot.attention_state = self._human_guard.state_label
                        self._emit_snapshot(snapshot)
            if (
                not in_mail_claim
                and (live_bot_ref or raw_bot_ref)
                and last_scene in self._SAFE_MAIL_SCENES
                and isinstance(last_screen, np.ndarray)
            ):
                in_mail_claim = True
                prev_progress = snapshot.progress_text
                mail_bot = live_bot_ref[0] if live_bot_ref else raw_bot_ref[0]
                try:
                    claimed = self._mail_claimer.maybe_claim(
                        mail_bot,
                        last_screen,
                        _scaled_sleep,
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
            reconnect_prev_progress: list[str] = [""]

            def _on_reconnecting(is_waiting: bool, waited: float) -> None:
                if recorder is not None:
                    recorder.set_paused_tracking(is_waiting)
                    recorder.record_event(
                        "reconnect",
                        "waiting" if is_waiting else f"recovered ({waited:.1f}s)",
                    )
                if is_waiting:
                    reconnect_prev_progress[0] = snapshot.progress_text
                    snapshot.progress_text = "网络波动，等待「正在连接......」恢复..."
                    self._emit_snapshot(snapshot)
                else:
                    if reconnect_prev_progress[0]:
                        snapshot.progress_text = reconnect_prev_progress[0]
                    self._emit_snapshot(snapshot)

            if hasattr(raw_bot, "set_reconnect_hooks"):
                raw_bot.set_reconnect_hooks(
                    sleep_fn=_scaled_sleep,
                    on_reconnecting=_on_reconnecting,
                )

            bot = _LiveBotProxy(
                raw_bot,
                on_scene=_on_live_scene,
                on_navigate=_on_live_navigate,
                recorder=recorder,
                on_nav_error=_on_live_nav_error,
                human_guard=self._human_guard,
                sleep_fn=_scaled_sleep,
                raw_sleep_fn=self.controller.sleep,
                on_circuit_breaker=_on_circuit_breaker,
            )
            live_bot_ref.append(bot)
            device = getattr(
                getattr(raw_bot, "controller", None), "device", None
            ) or getattr(
                getattr(raw_bot, "capturer", None), "device", None
            )
            if device is not None:
                self.controller.checkpoint()
                snapshot.progress_text = "正在检查阴阳师游戏运行状态..."
                self._emit_snapshot(snapshot)
                if _supports_kwarg(self._ensure_game_running_fn, "sleep_fn"):
                    ensure_res = self._ensure_game_running_fn(
                        device, sleep_fn=self.controller.sleep
                    )
                else:
                    ensure_res = self._ensure_game_running_fn(device)
                game_launched = (
                    bool(ensure_res[0])
                    if isinstance(ensure_res, tuple)
                    else bool(ensure_res)
                )
                if game_launched:
                    snapshot.progress_text = "已自动启动阴阳师，等待进入游戏界面..."
                    self._emit_snapshot(snapshot)
                    boot_scene = _wait_game_boot_and_skip_intro(bot)
                    if boot_scene == Scene.TITLE_SCREEN:
                        snapshot.progress_text = "检测到登录界面，正在自动进入庭院..."
                        self._emit_snapshot(snapshot)
                        _navigate_with_control(
                            bot, Scene.COURTYARD, self.controller
                        )
                else:
                    init_scene, _ = bot.detect_current_scene()
                    if init_scene == Scene.UNKNOWN:
                        snapshot.progress_text = "游戏正在加载或播放动画，正在自动跳过并进入游戏..."
                        self._emit_snapshot(snapshot)
                        boot_scene = _wait_game_boot_and_skip_intro(bot)
                        if boot_scene == Scene.TITLE_SCREEN:
                            snapshot.progress_text = "检测到登录界面，正在自动进入庭院..."
                            self._emit_snapshot(snapshot)
                            _navigate_with_control(
                                bot, Scene.COURTYARD, self.controller
                            )
                    elif init_scene == Scene.TITLE_SCREEN:
                        snapshot.progress_text = "检测到登录界面，正在自动进入庭院..."
                        self._emit_snapshot(snapshot)
                        _navigate_with_control(
                            bot, Scene.COURTYARD, self.controller
                        )
            exec_tasks = perturb_independent_tasks(
                tasks,
                enabled=self._human_guard.config.daily_task_order_perturbation_enabled,
                rng=self._human_guard._rng,
            )
            logger.info("已连接设备，开始按顺序执行 %d 个任务", len(exec_tasks))

            for idx, task in enumerate(exec_tasks):
                self.controller.checkpoint()
                _maybe_auto_offline_rest()
                if idx > 0:
                    self._human_guard.task_transition_pause(
                        self.controller.sleep, on_status=_set_rest_status
                    )
                current_task_ref[0] = task
                task.status = TaskStatus.RUNNING
                task.result_summary = ""
                self._emit_task(idx, task)
                if recorder is not None:
                    recorder.record_event(
                        "task_start",
                        f"[{idx + 1}/{len(tasks)}] {task.task_type.label}: {task.config_summary()}",
                    )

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

                is_custom_script = isinstance(task.config, CustomScriptConfig)
                if is_custom_script:
                    assert isinstance(task.config, CustomScriptConfig)
                    dsl_name = task.config.name
                    dsl_code = task.config.code
                    dsl_params: dict[str, Any] = {}
                    snapshot.current_task_name = (
                        f"[{idx + 1}/{len(tasks)}] {dsl_name}"
                    )
                    snapshot.progress_text = f"执行脚本：{dsl_name}"
                else:
                    dsl_name, dsl_params = config_to_dsl_call(task.config)
                    dsl_code = load_builtin_script(dsl_name).code
                    snapshot.progress_text = (
                        f"{task.task_type.label}：{task.config_summary()}"
                    )
                self._emit_snapshot(snapshot)

                last_explore_stats: Optional[ExplorationStats] = None
                last_realm_stats: Optional[RealmRaidStats] = None
                last_soul_stats: Optional[SoulZoneStats] = None
                last_awakening_stats: Optional[AwakeningZoneStats] = None
                last_secret_stats: Optional[SecretZoneStats] = None
                last_shikigami_stats: Optional[ShikigamiChallengeStats] = None
                last_wanted_stats: Optional[WantedQuestsStats] = None
                last_equip_stats: Optional[EquipSoulsStats] = None

                def _sync_bonuses(
                    desired: BonusInput,
                    *,
                    task_kind: str,
                    allow_battle_prepare: bool = True,
                ) -> None:
                    normalized = normalize_bonuses(desired)
                    if not normalized and not self._bonus_manager.active_bonuses:
                        return
                    sync_kwargs: dict[str, Any] = {
                        "task_kind": task_kind,
                        "allow_battle_prepare": allow_battle_prepare,
                    }
                    if _supports_kwarg(self._bonus_manager.sync_for_task, "sleep_fn"):
                        sync_kwargs["sleep_fn"] = _scaled_sleep
                    self._bonus_manager.sync_for_task(
                        bot,
                        normalized,
                        **sync_kwargs,
                    )

                def _script_run_explore(
                    exp_cfg: ExplorationConfig,
                ) -> ExplorationStats:
                    nonlocal active_runner, base_battles, base_stamina, last_explore_stats
                    _sync_bonuses(
                        exp_cfg.bonuses,
                        task_kind="explore",
                        allow_battle_prepare=True,
                    )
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
                        f"[{dsl_name}] 探索({exp_cfg.difficulty})"
                        if is_custom_script
                        else f"探索中：{task.config_summary()}"
                    )
                    snapshot.last_stop_reason = "—"
                    self._emit_snapshot(snapshot)
                    effective_exp_cfg = (
                        replace(exp_cfg, timing_cache_path=DEFAULT_BATTLE_TIMING_CACHE)
                        if exp_cfg.timing_cache_path is None
                        else exp_cfg
                    )
                    explore_kwargs: dict[str, Any] = {"sleep_fn": _live_sleep}
                    if _supports_kwarg(self._explore_factory, "on_battle_prepare"):
                        explore_kwargs["on_battle_prepare"] = lambda _b=effective_exp_cfg.bonuses: _sync_bonuses(
                            _b,
                            task_kind="explore",
                            allow_battle_prepare=True,
                        )
                    runner = self._explore_factory(
                        bot, effective_exp_cfg, **explore_kwargs
                    )
                    active_runner = runner
                    rate_estimator.begin_segment("explore", time.monotonic())
                    estats_opt: Optional[ExplorationStats] = None
                    try:
                        estats: ExplorationStats = runner.run()
                        estats_opt = estats
                    finally:
                        active_runner = None
                        rate_estimator.end_segment(
                            time.monotonic(),
                            stamina_delta=estats_opt.stamina_consumed if estats_opt else 0,
                            tickets_gained=estats_opt.realm_tickets_gained if estats_opt else 0,
                        )
                    last_explore_stats = estats
                    base_battles += estats.battles_completed
                    base_stamina += estats.stamina_consumed
                    snapshot.total_battles = base_battles
                    snapshot.stamina_consumed = base_stamina
                    est_sps = rate_estimator.estimate_sec_per_stamina()
                    if est_sps is not None:
                        snapshot.estimated_sec_per_stamina = est_sps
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
                    raw_reason = (
                        estats.stop_reason.value
                        if estats.stop_reason is not None
                        else "completed"
                    )
                    snapshot.last_stop_reason = format_stop_reason(raw_reason)
                    self._emit_snapshot(snapshot)
                    if recorder is not None and raw_reason in ABNORMAL_STOP_REASONS:
                        recorder.dump_incident(
                            f"abnormal_{raw_reason}",
                            detail=f"探索异常停止: {raw_reason}",
                            snapshot=_debug_snapshot_dict(),
                            task_info=_debug_task_dict(),
                        )
                    return estats

                def _script_run_realm(
                    realm_cfg: RealmRaidConfig,
                ) -> RealmRaidStats:
                    nonlocal active_runner, base_battles, base_wins, base_losses, last_realm_stats
                    # 结界突破战斗准备界面禁止开加成，必须在庭院完成差集切换
                    _sync_bonuses(
                        realm_cfg.bonuses,
                        task_kind="realm_raid",
                        allow_battle_prepare=False,
                    )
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
                    snapshot.progress_text = (
                        f"[{dsl_name}] 结界突破"
                        if is_custom_script
                        else f"结界突破中：{task.config_summary()}"
                    )
                    snapshot.last_stop_reason = "—"
                    self._emit_snapshot(snapshot)
                    runner = self._realm_factory(
                        bot, realm_cfg, sleep_fn=_live_sleep
                    )
                    active_runner = runner
                    rate_estimator.begin_segment("raid", time.monotonic())
                    rstats_opt: Optional[RealmRaidStats] = None
                    try:
                        rstats_local: RealmRaidStats = runner.run()
                        rstats_opt = rstats_local
                    finally:
                        active_runner = None
                        rate_estimator.end_segment(
                            time.monotonic(),
                            raid_battles=rstats_opt.battles_attempted if rstats_opt else 0,
                        )
                    last_realm_stats = rstats_local
                    base_battles += rstats_local.battles_attempted
                    base_wins += rstats_local.battles_won
                    base_losses += rstats_local.battles_lost
                    snapshot.total_battles = base_battles
                    snapshot.total_wins = base_wins
                    snapshot.total_losses = base_losses
                    est_sps = rate_estimator.estimate_sec_per_stamina()
                    if est_sps is not None:
                        snapshot.estimated_sec_per_stamina = est_sps
                    if rstats_local.last_tickets is not None:
                        snapshot.realm_tickets = (
                            f"{rstats_local.last_tickets[0]}/"
                            f"{rstats_local.last_tickets[1]}"
                        )
                    snapshot.current_scene = format_scene_name(
                        rstats_local.stopped_scene
                    )
                    raw_reason = (
                        rstats_local.stop_reason.value
                        if rstats_local.stop_reason is not None
                        else "completed"
                    )
                    snapshot.last_stop_reason = format_stop_reason(raw_reason)
                    self._emit_snapshot(snapshot)
                    if recorder is not None and raw_reason in ABNORMAL_STOP_REASONS:
                        recorder.dump_incident(
                            f"abnormal_{raw_reason}",
                            detail=f"结界突破异常停止: {raw_reason}",
                            snapshot=_debug_snapshot_dict(),
                            task_info=_debug_task_dict(),
                        )
                    return rstats_local

                def _script_run_equip_souls(
                    equip_cfg: EquipSoulsConfig,
                ) -> EquipSoulsStats:
                    nonlocal active_runner, last_equip_stats
                    target_label = (
                        f"{equip_cfg.group_name}/{equip_cfg.team_name}"
                        if equip_cfg.group_name.strip()
                        else equip_cfg.team_name
                    )
                    snapshot.progress_text = (
                        f"[{dsl_name}] 装备御魂({target_label})"
                        if is_custom_script
                        else f"装备御魂：{task.config_summary()}"
                    )
                    snapshot.last_stop_reason = "—"
                    self._emit_snapshot(snapshot)
                    runner = self._equip_souls_factory(
                        bot, equip_cfg, sleep_fn=_live_sleep
                    )
                    active_runner = runner
                    rate_estimator.begin_segment("other", time.monotonic())
                    try:
                        estats_local: EquipSoulsStats = runner.run()
                    finally:
                        active_runner = None
                        rate_estimator.end_segment(time.monotonic())
                    last_equip_stats = estats_local
                    snapshot.current_scene = format_scene_name(
                        estats_local.stopped_scene
                    )
                    raw_reason = (
                        estats_local.stop_reason.value
                        if estats_local.stop_reason is not None
                        else "completed"
                    )
                    snapshot.last_stop_reason = format_stop_reason(raw_reason)
                    self._emit_snapshot(snapshot)
                    if recorder is not None and raw_reason in ABNORMAL_STOP_REASONS:
                        recorder.dump_incident(
                            f"abnormal_{raw_reason}",
                            detail=f"装备御魂异常停止: {raw_reason}",
                            snapshot=_debug_snapshot_dict(),
                            task_info=_debug_task_dict(),
                        )
                    return estats_local

                def _script_run_soul_zone(
                    soul_cfg: SoulZoneConfig,
                ) -> SoulZoneStats:
                    nonlocal active_runner, base_battles, base_losses, base_stamina, last_soul_stats
                    _sync_bonuses(
                        soul_cfg.bonuses,
                        task_kind="soul_zone",
                        allow_battle_prepare=True,
                    )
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
                        f"[{dsl_name}] 御魂({soul_cfg.dungeon.label}·{soul_cfg.resolved_stage})"
                        if is_custom_script
                        else f"御魂中：{task.config_summary()}"
                    )
                    snapshot.last_stop_reason = "—"
                    self._emit_snapshot(snapshot)
                    soul_kwargs: dict[str, Any] = {"sleep_fn": _live_sleep}
                    if _supports_kwarg(self._soul_zone_factory, "on_battle_prepare"):
                        soul_kwargs["on_battle_prepare"] = lambda _b=soul_cfg.bonuses: _sync_bonuses(
                            _b,
                            task_kind="soul_zone",
                            allow_battle_prepare=True,
                        )
                    runner = self._soul_zone_factory(
                        bot, soul_cfg, **soul_kwargs
                    )
                    active_runner = runner
                    seg_kind: Literal["soul_stamina", "other"] = (
                        "other" if soul_cfg.dungeon is SoulDungeon.SOUGENBI else "soul_stamina"
                    )
                    rate_estimator.begin_segment(seg_kind, time.monotonic())
                    sstats_opt: Optional[SoulZoneStats] = None
                    try:
                        sstats_local: SoulZoneStats = runner.run()
                        sstats_opt = sstats_local
                    finally:
                        active_runner = None
                        rate_estimator.end_segment(
                            time.monotonic(),
                            stamina_delta=sstats_opt.stamina_consumed if sstats_opt else 0,
                        )
                    last_soul_stats = sstats_local
                    base_battles += sstats_local.battles_completed
                    base_losses += sstats_local.battles_lost
                    base_stamina += sstats_local.stamina_consumed
                    snapshot.total_battles = base_battles
                    snapshot.total_losses = base_losses
                    snapshot.stamina_consumed = base_stamina
                    est_sps = rate_estimator.estimate_sec_per_stamina()
                    if est_sps is not None:
                        snapshot.estimated_sec_per_stamina = est_sps
                    if sstats_local.last_stamina is not None:
                        snapshot.current_stamina = sstats_local.last_stamina
                    snapshot.current_scene = format_scene_name(
                        sstats_local.stopped_scene
                    )
                    raw_reason = (
                        sstats_local.stop_reason.value
                        if sstats_local.stop_reason is not None
                        else "completed"
                    )
                    snapshot.last_stop_reason = format_stop_reason(raw_reason)
                    self._emit_snapshot(snapshot)
                    if recorder is not None and raw_reason in ABNORMAL_STOP_REASONS:
                        recorder.dump_incident(
                            f"abnormal_{raw_reason}",
                            detail=f"御魂副本异常停止: {raw_reason}",
                            snapshot=_debug_snapshot_dict(),
                            task_info=_debug_task_dict(),
                        )
                    return sstats_local

                def _script_run_awakening_zone(
                    awk_cfg: AwakeningZoneConfig,
                ) -> AwakeningZoneStats:
                    nonlocal active_runner, base_battles, base_losses, base_stamina, last_awakening_stats
                    _sync_bonuses(
                        awk_cfg.bonuses,
                        task_kind="awakening_zone",
                        allow_battle_prepare=True,
                    )
                    cur_scene, _ = bot.detect_current_scene()
                    if cur_scene == Scene.TITLE_SCREEN:
                        _navigate_with_control(
                            bot, Scene.COURTYARD, self.controller
                        )
                        cur_scene = Scene.COURTYARD
                    if cur_scene not in (Scene.AWAKENING_ZONE, Scene.AWAKENING_ZONE_DETAIL):
                        _navigate_with_control(
                            bot, Scene.AWAKENING_ZONE, self.controller
                        )
                    snapshot.progress_text = (
                        f"[{dsl_name}] 觉醒({awk_cfg.dungeon.label}·{awk_cfg.resolved_stage})"
                        if is_custom_script
                        else f"觉醒中：{task.config_summary()}"
                    )
                    snapshot.last_stop_reason = "—"
                    self._emit_snapshot(snapshot)
                    awk_kwargs: dict[str, Any] = {"sleep_fn": _live_sleep}
                    if _supports_kwarg(self._awakening_zone_factory, "on_battle_prepare"):
                        awk_kwargs["on_battle_prepare"] = lambda _b=awk_cfg.bonuses: _sync_bonuses(
                            _b,
                            task_kind="awakening_zone",
                            allow_battle_prepare=True,
                        )
                    runner = self._awakening_zone_factory(
                        bot, awk_cfg, **awk_kwargs
                    )
                    active_runner = runner
                    rate_estimator.begin_segment("soul_stamina", time.monotonic())
                    astats_opt: Optional[AwakeningZoneStats] = None
                    try:
                        astats_local: AwakeningZoneStats = runner.run()
                        astats_opt = astats_local
                    finally:
                        active_runner = None
                        rate_estimator.end_segment(
                            time.monotonic(),
                            stamina_delta=astats_opt.stamina_consumed if astats_opt else 0,
                        )
                    last_awakening_stats = astats_local
                    base_battles += astats_local.battles_completed
                    base_losses += astats_local.battles_lost
                    base_stamina += astats_local.stamina_consumed
                    snapshot.total_battles = base_battles
                    snapshot.total_losses = base_losses
                    snapshot.stamina_consumed = base_stamina
                    est_sps = rate_estimator.estimate_sec_per_stamina()
                    if est_sps is not None:
                        snapshot.estimated_sec_per_stamina = est_sps
                    if astats_local.last_stamina is not None:
                        snapshot.current_stamina = astats_local.last_stamina
                    snapshot.current_scene = format_scene_name(
                        astats_local.stopped_scene
                    )
                    raw_reason = (
                        astats_local.stop_reason.value
                        if astats_local.stop_reason is not None
                        else "completed"
                    )
                    snapshot.last_stop_reason = format_stop_reason(raw_reason)
                    self._emit_snapshot(snapshot)
                    if recorder is not None and raw_reason in ABNORMAL_STOP_REASONS:
                        recorder.dump_incident(
                            f"abnormal_{raw_reason}",
                            detail=f"觉醒材料异常停止: {raw_reason}",
                            snapshot=_debug_snapshot_dict(),
                            task_info=_debug_task_dict(),
                        )
                    return astats_local

                def _script_run_secret_zone(
                    sz_cfg: SecretZoneConfig,
                ) -> SecretZoneStats:
                    nonlocal active_runner, base_battles, base_losses, base_stamina, last_secret_stats
                    cur_scene, _ = bot.detect_current_scene()
                    if cur_scene not in (Scene.SECRET_ZONE, Scene.SECRET_ZONE_DETAIL):
                        _navigate_with_control(bot, Scene.SECRET_ZONE, self.controller)
                    runner = self._secret_zone_factory(
                        bot, sz_cfg, sleep_fn=_live_sleep
                    )
                    active_runner = runner
                    try:
                        sz_stats: SecretZoneStats = runner.run()
                    finally:
                        active_runner = None
                    last_secret_stats = sz_stats
                    base_battles += sz_stats.battles_completed
                    base_losses += sz_stats.battles_lost
                    base_stamina += sz_stats.stamina_consumed
                    snapshot.total_battles = base_battles
                    snapshot.total_losses = base_losses
                    snapshot.stamina_consumed = base_stamina
                    if sz_stats.last_stamina is not None:
                        snapshot.current_stamina = sz_stats.last_stamina
                    snapshot.current_scene = format_scene_name(sz_stats.stopped_scene)
                    raw_reason = (
                        sz_stats.stop_reason.value if sz_stats.stop_reason else "completed"
                    )
                    snapshot.last_stop_reason = format_stop_reason(raw_reason)
                    self._emit_snapshot(snapshot)
                    return sz_stats

                def _script_run_shikigami_challenge(
                    sc_cfg: ShikigamiChallengeConfig,
                ) -> ShikigamiChallengeStats:
                    nonlocal active_runner, base_battles, base_losses, last_shikigami_stats
                    runner = self._shikigami_challenge_factory(
                        bot, sc_cfg, sleep_fn=_live_sleep
                    )
                    active_runner = runner
                    try:
                        sc_stats: ShikigamiChallengeStats = runner.run()
                    finally:
                        active_runner = None
                    last_shikigami_stats = sc_stats
                    base_battles += sc_stats.battles_completed
                    base_losses += sc_stats.battles_lost
                    snapshot.total_battles = base_battles
                    snapshot.total_losses = base_losses
                    snapshot.current_scene = format_scene_name(sc_stats.stopped_scene)
                    raw_reason = (
                        sc_stats.stop_reason.value if sc_stats.stop_reason else "completed"
                    )
                    snapshot.last_stop_reason = format_stop_reason(raw_reason)
                    self._emit_snapshot(snapshot)
                    return sc_stats

                def _script_run_wanted_quests(
                    wq_cfg: WantedQuestsConfig,
                ) -> WantedQuestsStats:
                    nonlocal active_runner, base_battles, base_losses, base_stamina, last_wanted_stats
                    cur_scene, _ = bot.detect_current_scene()
                    if cur_scene not in (Scene.WANTED_QUESTS, Scene.WANTED_QUESTS_DETAIL):
                        _navigate_with_control(bot, Scene.WANTED_QUESTS, self.controller)
                    runner = self._wanted_quests_factory(
                        bot,
                        wq_cfg,
                        sleep_fn=_live_sleep,
                        secret_zone_runner_factory=self._secret_zone_factory,
                        shikigami_challenge_runner_factory=self._shikigami_challenge_factory,
                        exploration_runner_factory=self._explore_factory,
                        soul_zone_runner_factory=self._soul_zone_factory,
                        awakening_zone_runner_factory=self._awakening_zone_factory,
                    )
                    active_runner = runner
                    try:
                        wq_stats: WantedQuestsStats = runner.run()
                    finally:
                        active_runner = None
                    last_wanted_stats = wq_stats
                    base_battles += wq_stats.battles_completed
                    base_losses += wq_stats.battles_lost
                    base_stamina += wq_stats.stamina_consumed
                    snapshot.total_battles = base_battles
                    snapshot.total_losses = base_losses
                    snapshot.stamina_consumed = base_stamina
                    snapshot.current_scene = format_scene_name(wq_stats.stopped_scene)
                    raw_reason = (
                        wq_stats.stop_reason.value if wq_stats.stop_reason else "completed"
                    )
                    snapshot.last_stop_reason = format_stop_reason(raw_reason)
                    self._emit_snapshot(snapshot)
                    return wq_stats

                def _script_return_courtyard() -> None:
                    _navigate_with_control(
                        bot, Scene.COURTYARD, self.controller
                    )

                def _script_shutdown_emulator() -> bool:
                    nonlocal emulator_shut_down
                    if (
                        self._bonus_manager.active_bonuses
                        or self._bonus_manager.managed_bonuses
                    ):
                        snapshot.progress_text = "关机前关闭已开启的加成..."
                        self._emit_snapshot(snapshot)
                        if _supports_kwarg(self._bonus_manager.cleanup, "sleep_fn"):
                            self._bonus_manager.cleanup(bot, sleep_fn=_scaled_sleep)
                        else:
                            self._bonus_manager.cleanup(bot)
                    snapshot.progress_text = "正在关闭模拟器..."
                    self._emit_snapshot(snapshot)
                    device = getattr(
                        getattr(raw_bot, "controller", None), "device", None
                    ) or getattr(
                        getattr(raw_bot, "capturer", None), "device", None
                    )
                    ok = bool(self._shutdown_emulator_fn(device))
                    emulator_shut_down = True
                    snapshot.current_scene = "已关机"
                    snapshot.last_stop_reason = "模拟器已关机"
                    self._emit_snapshot(snapshot)
                    return ok

                def _script_probe_resource(
                    st: ScriptState, group: str, force: bool
                ) -> set[str]:
                    return probe_resource_group(
                        bot,
                        st,
                        group,
                        sleep_fn=_live_sleep,
                        navigate_fn=lambda target: _navigate_with_control(
                            bot, target, self.controller
                        ),
                        force=force,
                    )

                def _script_set_schedule(profile_str: str) -> str:
                    profile = normalize_schedule_profile(profile_str)
                    if self._schedule_manager is not None:
                        self._schedule_manager.set_profile(profile)
                        _sync_schedule_snapshot()
                    else:
                        snapshot.schedule_profile = profile.label
                    self._emit_snapshot(snapshot)
                    if self._on_schedule_profile_changed is not None:
                        self._on_schedule_profile_changed(profile)
                    return profile.value

                sched_clock_fn = (
                    self._schedule_manager.time_fn
                    if self._schedule_manager is not None
                    else time.monotonic
                )
                sched_wall_clock_fn = (
                    self._schedule_manager.wall_clock_fn
                    if self._schedule_manager is not None
                    else datetime.now
                )
                initial_script_state = (
                    ScriptState(
                        schedule_profile=self._schedule_manager.profile.value,
                        _clock=sched_clock_fn,
                        _wall_clock=sched_wall_clock_fn,
                    )
                    if self._schedule_manager is not None
                    else None
                )
                interp = ScriptInterpreter(
                    run_exploration=_script_run_explore,
                    run_realm_raid=_script_run_realm,
                    run_soul_zone=_script_run_soul_zone,
                    run_awakening_zone=_script_run_awakening_zone,
                    run_secret_zone=_script_run_secret_zone,
                    run_shikigami_challenge=_script_run_shikigami_challenge,
                    run_wanted_quests=_script_run_wanted_quests,
                    run_equip_souls=_script_run_equip_souls,
                    return_courtyard=_script_return_courtyard,
                    shutdown_emulator=_script_shutdown_emulator,
                    set_schedule=_script_set_schedule,
                    resource_prober=_script_probe_resource,
                    sleep_fn=_live_sleep,
                    checkpoint_fn=self.controller.checkpoint,
                    clock_fn=sched_clock_fn,
                    wall_clock_fn=sched_wall_clock_fn,
                    initial_state=initial_script_state,
                )
                active_script_state_ref[0] = interp.state
                try:
                    script_state: ScriptState = interp.execute(
                        dsl_code, params=dsl_params
                    )
                finally:
                    active_script_state_ref[0] = None

                if task.task_type is TaskType.EXPLORATION and last_explore_stats is not None:
                    task.result_summary = (
                        f"{last_explore_stats.chapters_completed}轮/"
                        f"{last_explore_stats.battles_completed}战/"
                        f"体力-{last_explore_stats.stamina_consumed}"
                    )
                elif task.task_type is TaskType.REALM_RAID and last_realm_stats is not None:
                    task.result_summary = (
                        f"胜{last_realm_stats.battles_won}/"
                        f"负{last_realm_stats.battles_lost}/"
                        f"刷新{last_realm_stats.refreshes}"
                    )
                elif task.task_type is TaskType.SOUL_ZONE and last_soul_stats is not None:
                    if last_soul_stats.dungeon is SoulDungeon.SOUGENBI:
                        task.result_summary = f"{last_soul_stats.battles_completed}战"
                    else:
                        task.result_summary = (
                            f"{last_soul_stats.battles_completed}战/"
                            f"体力-{last_soul_stats.stamina_consumed}"
                        )
                elif task.task_type is TaskType.AWAKENING_ZONE and last_awakening_stats is not None:
                    task.result_summary = (
                        f"{last_awakening_stats.battles_completed}战/"
                        f"体力-{last_awakening_stats.stamina_consumed}"
                    )
                elif task.task_type is TaskType.SECRET_ZONE and last_secret_stats is not None:
                    task.result_summary = (
                        f"{last_secret_stats.battles_completed}战/"
                        f"体力-{last_secret_stats.stamina_consumed}"
                    )
                elif (
                    task.task_type is TaskType.SHIKIGAMI_CHALLENGE
                    and last_shikigami_stats is not None
                ):
                    task.result_summary = (
                        f"{last_shikigami_stats.battles_completed}战/"
                        f"券-{last_shikigami_stats.tickets_consumed}"
                    )
                elif task.task_type is TaskType.WANTED_QUESTS and last_wanted_stats is not None:
                    task.result_summary = (
                        f"完成{last_wanted_stats.bounties_completed}个/"
                        f"{last_wanted_stats.battles_completed}战/"
                        f"领奖{last_wanted_stats.rewards_claimed}"
                    )
                elif task.task_type is TaskType.EQUIP_SOULS and last_equip_stats is not None:
                    assert isinstance(task.config, EquipSoulsConfig)
                    raw_reason = (
                        last_equip_stats.stop_reason.value
                        if last_equip_stats.stop_reason
                        else "completed"
                    )
                    if last_equip_stats.stop_reason is EquipSoulsStopReason.GROUP_NOT_FOUND:
                        task.result_summary = f"无此分组「{task.config.group_name}」"
                    elif last_equip_stats.stop_reason is EquipSoulsStopReason.TEAM_NOT_FOUND:
                        target_desc = (
                            f"{task.config.group_name}/{task.config.team_name}"
                            if task.config.group_name
                            else task.config.team_name
                        )
                        task.result_summary = f"无此阵容「{target_desc}」"
                    else:
                        task.result_summary = format_stop_reason(raw_reason)
                else:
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
                if emulator_shut_down:
                    logger.info("模拟器已关机，提前结束后续队列任务")
                    break

            if (
                not emulator_shut_down
                and (
                    self._bonus_manager.active_bonuses
                    or self._bonus_manager.managed_bonuses
                )
            ):
                self.controller.checkpoint()
                snapshot.progress_text = "正在关闭本次开启的加成..."
                self._emit_snapshot(snapshot)
                if _supports_kwarg(self._bonus_manager.cleanup, "sleep_fn"):
                    self._bonus_manager.cleanup(bot, sleep_fn=_scaled_sleep)
                else:
                    self._bonus_manager.cleanup(bot)

            if self._return_to_courtyard and not emulator_shut_down:
                self.controller.checkpoint()
                snapshot.progress_text = "正在返回庭院..."
                self._emit_snapshot(snapshot)
                _navigate_with_control(bot, Scene.COURTYARD, self.controller)
                snapshot.current_scene = format_scene_name(Scene.COURTYARD)

            snapshot.finished_at = time.monotonic()
            snapshot.run_state = RunState.IDLE
            if emulator_shut_down:
                snapshot.progress_text = "模拟器已关机，任务队列已结束"
            else:
                snapshot.progress_text = f"全部 {len(tasks)} 个任务已执行完成"
            logger.info(
                "队列执行完成：共完成 %d/%d 个任务",
                snapshot.completed_tasks,
                len(tasks),
            )
            self._emit_snapshot(snapshot)
            return snapshot

        except CircuitBreakerTrippedError as exc:
            logger.error("防卡死熔断安全停机: %s", exc)
            _sync_live_stats()
            for idx, task in enumerate(tasks):
                if task.status in (TaskStatus.RUNNING, TaskStatus.PAUSED):
                    task.status = TaskStatus.STOPPED
                    task.result_summary = f"连击熔断: {exc}"
                    self._emit_task(idx, task)
            snapshot.finished_at = time.monotonic()
            snapshot.run_state = RunState.IDLE
            snapshot.progress_text = f"熔断安全停止：{exc}"
            snapshot.last_stop_reason = format_stop_reason("circuit_breaker_tripped")
            self._emit_snapshot(snapshot)
            return snapshot

        except DailyLimitReachedError as exc:
            logger.info("达到每日运行时长上限，任务队列安全停止: %s", exc)
            _sync_live_stats()
            for idx, task in enumerate(tasks):
                if task.status in (TaskStatus.RUNNING, TaskStatus.PAUSED):
                    task.status = TaskStatus.STOPPED
                    task.result_summary = "达每日上限"
                    self._emit_task(idx, task)
            snapshot.finished_at = time.monotonic()
            snapshot.run_state = RunState.IDLE
            snapshot.progress_text = str(exc)
            snapshot.last_stop_reason = format_stop_reason("daily_limit_reached")
            self._emit_snapshot(snapshot)
            return snapshot

        except ExecutionStopped:
            logger.info("收到停止信号，任务队列已安全停止")
            _sync_live_stats()
            if recorder is not None and recorder.should_dump_manual_stop():
                recorder.dump_incident(
                    "manual_stop",
                    detail="用户手动停止（静默保留现场供排查）",
                    snapshot=_debug_snapshot_dict(),
                    task_info=_debug_task_dict(),
                )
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
            if recorder is not None:
                recorder.dump_incident(
                    "exception",
                    detail=f"{type(exc).__name__}: {exc}",
                    tb=traceback.format_exc(),
                    snapshot=_debug_snapshot_dict(),
                    task_info=_debug_task_dict(),
                    force=True,
                )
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

        finally:
            self.controller.set_on_pause_duration(None)
            if self._schedule_manager is not None:
                self._schedule_manager.account_active_time()
                self._schedule_manager.save_state()
            if recorder is not None:
                recorder.detach_logger()


def build_default_exploration_config(
    *,
    difficulty: Literal["困难", "普通"] = "困难",
    max_chapters: int = 2,
    target_buffs: Optional[tuple[MonsterBuff, ...]] = None,
    stop_on_realm_tickets_full: bool = True,
    max_stamina_consume: Optional[int] = None,
    buff_match_mode: Literal["any", "all"] = "any",
    chapter_entry_point: Optional[Point] = Point(1450, 635),
    max_battles: int = 0,
    min_stamina: int = 3,
    repeat_chapter: bool = True,
    exit_when_no_target_monsters: bool = True,
    action_retries: int = 4,
    scene_wait_timeout: float = 30.0,
    preset_team: str = "",
    bonuses: BonusInput = (),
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
        bonuses=normalize_bonuses(bonuses),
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
    bonuses: BonusInput = (),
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
        bonuses=normalize_bonuses(bonuses),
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
    bonuses: BonusInput = (),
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
        bonuses=normalize_bonuses(bonuses),
    )


def build_default_awakening_zone_config(
    *,
    dungeon: Union[AwakeningDungeon, str] = AwakeningDungeon.FIRE,
    stage: str = "拾层",
    max_battles: int = 20,
    max_stamina_consume: Optional[int] = None,
    min_stamina: int = 6,
    ensure_team_locked: bool = True,
    ensure_auto_battle: bool = True,
    max_stage_scrolls: int = 4,
    action_retries: int = 4,
    scene_wait_timeout: float = 25.0,
    preset_team: str = "",
    bonuses: BonusInput = (),
) -> AwakeningZoneConfig:
    """构造 TUI 觉醒材料副本任务配置。"""
    parsed_dungeon = normalize_awakening_dungeon(dungeon)
    resolved_stage = stage.strip() or "拾层"
    return AwakeningZoneConfig(
        dungeon=parsed_dungeon,
        stage=resolved_stage,
        max_battles=max(0, max_battles),
        max_stamina_consume=max_stamina_consume,
        min_stamina=max(0, min_stamina),
        ensure_team_locked=ensure_team_locked,
        ensure_auto_battle=ensure_auto_battle,
        max_stage_scrolls=max(0, max_stage_scrolls),
        action_retries=max(1, action_retries),
        scene_wait_timeout=max(1.0, scene_wait_timeout),
        preset_team=preset_team.strip(),
        bonuses=normalize_bonuses(bonuses),
    )


def build_default_secret_zone_config(
    *,
    zone_name: str = "",
    stage: str = "",
    max_battles: int = 10,
    max_stamina_consume: Optional[int] = None,
    min_stamina: int = 3,
    stop_on_defeat: bool = True,
    preset_team: str = "",
) -> SecretZoneConfig:
    """构造 TUI 秘闻副本任务配置。"""
    return SecretZoneConfig(
        zone_name=zone_name.strip(),
        stage=stage.strip(),
        max_battles=max(0, max_battles),
        max_stamina_consume=max_stamina_consume,
        min_stamina=max(0, min_stamina),
        stop_on_defeat=stop_on_defeat,
        preset_team=preset_team.strip(),
    )


def build_default_shikigami_challenge_config(
    *,
    chapter_name: str = "",
    shikigami_name: str = "",
    max_battles: int = 1,
    min_tickets: int = 1,
    max_tickets_consume: Optional[int] = None,
    stop_on_defeat: bool = True,
    preset_team: str = "",
) -> ShikigamiChallengeConfig:
    """构造 TUI 式神挑战任务配置。"""
    return ShikigamiChallengeConfig(
        chapter_name=chapter_name.strip(),
        shikigami_name=shikigami_name.strip(),
        max_battles=max(0, max_battles),
        min_tickets=max(0, min_tickets),
        max_tickets_consume=max_tickets_consume,
        stop_on_defeat=stop_on_defeat,
        preset_team=preset_team.strip(),
    )


def build_default_wanted_quests_config(
    *,
    skip_demon_seal: bool = True,
    allow_challenge_ticket: bool = True,
    max_bounties: int = 4,
    max_battles: int = 0,
    preset_team: str = "",
) -> WantedQuestsConfig:
    """构造 TUI 悬赏封印任务配置。"""
    return WantedQuestsConfig(
        skip_demon_seal=skip_demon_seal,
        allow_challenge_ticket=allow_challenge_ticket,
        max_bounties=max(1, max_bounties),
        max_battles=max(0, max_battles),
        preset_team=preset_team.strip(),
    )
