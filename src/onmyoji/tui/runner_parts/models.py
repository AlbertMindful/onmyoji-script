"""TUI queue models, stamina ETA estimator, execution controller, and log handler."""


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


