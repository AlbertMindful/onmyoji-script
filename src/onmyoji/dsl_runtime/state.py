"""DSL runtime state, exceptions, control-flow signals, and option validators."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
import time
from typing import Any, Callable, Optional

from onmyoji.logger import get_logger
from onmyoji.tasks import (
    AwakeningZoneStopReason,
    EquipSoulsStopReason,
    MonsterBuff,
    RealmRaidStopReason,
    SecretZoneStopReason,
    ShikigamiChallengeStopReason,
    SoulZoneStopReason,
    StopReason,
    WantedQuestsStopReason,
    resolve_probe_group,
)
from onmyoji.types.types import Point

logger = get_logger("dsl")

DEFAULT_SCRIPTS_FILE = Path("configs") / "custom_scripts.json"
DEFAULT_SCRIPTS_DIR = Path("configs") / "scripts"
DEFAULT_BUILTIN_SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "builtin_scripts"
SCRIPT_FILE_SUFFIXES: tuple[str, ...] = (".oas", ".dsl")

DEFAULT_SCRIPT_TEMPLATE = """\
# 高层 .oas 脚本模板（按 F1 查看语法手册，Ctrl+Space 触发补全）
params:
    budget   = 1200 stamina
    reserve  = 300 stamina
    duration = 2h

# 托管模式：light（保守）/ medium（标准）/ heavy（高强）
schedule medium

# elapsed 为有效活跃耗时（自动扣除离线/休眠/暂停）；如需按真实时间或时刻停止，可组合：
# stop when elapsed >= duration or spent >= budget or wall_elapsed >= 24h or after 23:30
stop when elapsed >= duration or spent >= budget
keep reserve

whenever tickets full:
    raid with "默认/结界突破" until tickets empty

# 时钟区间示例（支持跨午夜，如 between 23:00 and 07:00）：
# whenever between 12:00 and 14:00:
#     wanted with "默认/悬赏"

repeat:
    explore hard (exp, drop) with "默认/探索" for 2 chapters

finally:
    log f"完成: 战斗 {battles} 场, 耗体 {stamina_spent}, 活跃 {elapsed_minutes:.1f}m / 墙上 {wall_elapsed_minutes:.1f}m"
    return courtyard
"""


class ScriptError(Exception):
    """Base error for custom automation scripts."""


class ScriptSyntaxError(ScriptError):
    """Syntax or disallowed AST construct error."""


class ScriptRuntimeError(ScriptError):
    """Runtime execution error inside a custom script."""


class _BreakSignal(Exception):
    pass


class _ContinueSignal(Exception):
    pass


class _ReturnSignal(Exception):
    def __init__(self, value: Any) -> None:
        self.value = value


class _StopSignal(Exception):
    def __init__(self, reason: str = "") -> None:
        self.reason = reason


@dataclass
class TaskRunResult:
    """Result returned by task APIs (`explore`, `realm_raid`, `equip_souls`, `farm_cycle`)."""

    ran: bool = True
    chapters: int = 0
    battles: int = 0
    wins: int = 0
    losses: int = 0
    refreshes: int = 0
    stamina: int = 0
    tickets: Optional[int] = None
    ticket_cap: int = 30
    cycles: int = 0
    team: str = ""
    group: str = ""
    stop_reason: str = ""

    @property
    def tickets_full(self) -> bool:
        return self.stop_reason == StopReason.REALM_TICKETS_FULL.value or (
            self.tickets is not None and self.tickets >= self.ticket_cap
        )

    @property
    def no_tickets(self) -> bool:
        return self.stop_reason == RealmRaidStopReason.NO_TICKETS.value or (
            self.tickets is not None and self.tickets <= 0
        )

    @property
    def no_stamina(self) -> bool:
        return self.stop_reason in (
            StopReason.INSUFFICIENT_STAMINA.value,
            StopReason.STAMINA_CONSUMED_LIMIT.value,
        )

    @property
    def equipped(self) -> bool:
        return self.stop_reason in (
            EquipSoulsStopReason.EQUIPPED.value,
            EquipSoulsStopReason.ALREADY_EQUIPPED.value,
        )

    def __bool__(self) -> bool:
        return self.ran


@dataclass
class ScriptState:
    """Live runtime state exposed as readable top-level English names."""

    tickets: Optional[int] = None
    ticket_cap: int = 30
    stamina: Optional[int] = None
    stamina_consumed: int = 0
    total_battles: int = 0
    total_wins: int = 0
    total_losses: int = 0
    last_stop_reason: str = ""
    out_of_stamina: bool = False
    current_team: str = ""
    current_group: str = ""
    challenge_tickets: Optional[int] = None
    orochi_scales: Optional[int] = None
    orochi_scales_cap: int = 8000
    golden_scales: Optional[int] = None
    awakening_materials: dict[str, tuple[Optional[int], Optional[int], Optional[int]]] = field(
        default_factory=dict
    )
    last_awakening_element: Optional[str] = None
    last_explore_battle_duration: Optional[float] = None
    explore_battle_timings: dict[str, tuple[float, bool]] = field(default_factory=dict)
    schedule_profile: str = "auto"
    started_at: Optional[float] = None
    excluded_seconds: float = 0.0
    _pause_started_at: Optional[float] = field(default=None, repr=False, compare=False)
    _clock: Callable[[], float] = field(
        default=time.monotonic, repr=False, compare=False
    )
    _wall_clock: Callable[[], datetime] = field(
        default=datetime.now, repr=False, compare=False
    )

    def begin_clock_pause(self) -> None:
        """冻结活跃耗时计时（用于自动离线、夜间休眠或手动暂停）。"""
        if self._pause_started_at is None:
            self._pause_started_at = self._clock()

    def end_clock_pause(self) -> float:
        """恢复活跃耗时计时，并将本次暂停/离线时长计入 excluded_seconds。"""
        if self._pause_started_at is None:
            return 0.0
        delta = max(0.0, float(self._clock() - self._pause_started_at))
        self.excluded_seconds += delta
        self._pause_started_at = None
        return delta

    def add_excluded_seconds(self, seconds: float) -> None:
        if seconds > 0:
            self.excluded_seconds += float(seconds)

    def _get_awakening_material(self, element: Optional[str], tier: int) -> Optional[int]:
        key = element or self.last_awakening_element
        if not key:
            return None
        triple = self.awakening_materials.get(key)
        if triple is None:
            return None
        return triple[tier]

    @property
    def awakening_high(self) -> Optional[int]:
        return self._get_awakening_material(None, 0)

    @property
    def awakening_mid(self) -> Optional[int]:
        return self._get_awakening_material(None, 1)

    @property
    def awakening_low(self) -> Optional[int]:
        return self._get_awakening_material(None, 2)

    @property
    def fire_high(self) -> Optional[int]:
        return self._get_awakening_material("fire", 0)

    @property
    def fire_mid(self) -> Optional[int]:
        return self._get_awakening_material("fire", 1)

    @property
    def fire_low(self) -> Optional[int]:
        return self._get_awakening_material("fire", 2)

    @property
    def wind_high(self) -> Optional[int]:
        return self._get_awakening_material("wind", 0)

    @property
    def wind_mid(self) -> Optional[int]:
        return self._get_awakening_material("wind", 1)

    @property
    def wind_low(self) -> Optional[int]:
        return self._get_awakening_material("wind", 2)

    @property
    def water_high(self) -> Optional[int]:
        return self._get_awakening_material("water", 0)

    @property
    def water_mid(self) -> Optional[int]:
        return self._get_awakening_material("water", 1)

    @property
    def water_low(self) -> Optional[int]:
        return self._get_awakening_material("water", 2)

    @property
    def thunder_high(self) -> Optional[int]:
        return self._get_awakening_material("thunder", 0)

    @property
    def thunder_mid(self) -> Optional[int]:
        return self._get_awakening_material("thunder", 1)

    @property
    def thunder_low(self) -> Optional[int]:
        return self._get_awakening_material("thunder", 2)

    @property
    def tickets_full(self) -> bool:
        return self.tickets is not None and self.tickets >= self.ticket_cap

    @property
    def tickets_empty(self) -> bool:
        return self.tickets is not None and self.tickets <= 0

    @property
    def has_tickets(self) -> bool:
        return self.tickets is None or self.tickets > 0

    @property
    def has_stamina(self) -> bool:
        return (not self.out_of_stamina) and (
            self.stamina is None or self.stamina >= 3
        )

    @property
    def wall_elapsed_seconds(self) -> float:
        """自脚本启动以来的真实墙上耗时（含自动离线、夜间休眠与暂停）。"""
        if self.started_at is None:
            return 0.0
        return max(0.0, float(self._clock() - self.started_at))

    @property
    def wall_elapsed_minutes(self) -> float:
        return self.wall_elapsed_seconds / 60.0

    @property
    def wall_elapsed_hours(self) -> float:
        return self.wall_elapsed_seconds / 3600.0

    @property
    def elapsed_seconds(self) -> float:
        """有效活跃耗时（自动扣除离线休整、夜间休眠与手动暂停时长）。"""
        if self.started_at is None:
            return 0.0
        now = self._clock()
        active_pause = (
            max(0.0, float(now - self._pause_started_at))
            if self._pause_started_at is not None
            else 0.0
        )
        return max(0.0, float(now - self.started_at) - self.excluded_seconds - active_pause)

    @property
    def elapsed_minutes(self) -> float:
        return self.elapsed_seconds / 60.0

    @property
    def elapsed_hours(self) -> float:
        return self.elapsed_seconds / 3600.0

    @property
    def clock(self) -> str:
        now_dt = self._wall_clock()
        return f"{now_dt.hour:02d}:{now_dt.minute:02d}"

    @property
    def clock_hour(self) -> int:
        return int(self._wall_clock().hour)

    @property
    def clock_minute(self) -> int:
        return int(self._wall_clock().minute)

    @property
    def stamina_per_hour(self) -> float:
        hours = self.elapsed_hours
        if hours <= 0 or self.stamina_consumed <= 0:
            return 0.0
        return self.stamina_consumed / hours

    @property
    def win_rate(self) -> float:
        decided = self.total_wins + self.total_losses
        if decided <= 0:
            return 0.0
        return (self.total_wins / decided) * 100.0


def _parse_difficulty(raw: Any) -> str:
    if not isinstance(raw, str):
        raise ScriptRuntimeError("difficulty must be 'hard' or 'normal'")
    key = raw.strip().lower()
    if key == "hard":
        return "困难"
    if key == "normal":
        return "普通"
    raise ScriptRuntimeError(f"Unsupported difficulty: {raw!r} (use 'hard' or 'normal')")


def _parse_buffs(raw: Any) -> Optional[tuple[MonsterBuff, ...]]:
    if raw is None:
        return None
    mapping = {
        "exp": MonsterBuff.EXP,
        "coin": MonsterBuff.COIN,
        "drop": MonsterBuff.DROP,
    }
    items = [raw] if isinstance(raw, (str, MonsterBuff)) else list(raw)
    result: list[MonsterBuff] = []
    for item in items:
        if isinstance(item, MonsterBuff):
            result.append(item)
        elif isinstance(item, str):
            key = item.strip().lower()
            if key in mapping:
                result.append(mapping[key])
            else:
                raise ScriptRuntimeError(
                    f"Unknown buff: {item!r} (valid: 'exp', 'coin', 'drop')"
                )
        else:
            raise ScriptRuntimeError(
                f"Invalid buff type: {type(item).__name__}"
            )
    return tuple(result) if result else None


_EXPLORE_TERMINAL_REASONS = frozenset(
    {
        StopReason.INSUFFICIENT_STAMINA.value,
        StopReason.STAMINA_CONSUMED_LIMIT.value,
        StopReason.REALM_TICKETS_FULL.value,
        StopReason.FAILED_TO_ENTER_CHAPTER.value,
        StopReason.UNSUPPORTED_SCENE.value,
    }
)

_REALM_TERMINAL_REASONS = frozenset(
    {
        RealmRaidStopReason.NO_TICKETS.value,
        RealmRaidStopReason.REFRESH_ON_COOLDOWN.value,
        RealmRaidStopReason.ALL_TARGETS_EXHAUSTED.value,
        RealmRaidStopReason.UNSUPPORTED_SCENE.value,
    }
)

_SOUL_ZONE_TERMINAL_REASONS = frozenset(
    {
        SoulZoneStopReason.INSUFFICIENT_STAMINA.value,
        SoulZoneStopReason.STAMINA_CONSUMED_LIMIT.value,
        SoulZoneStopReason.INSUFFICIENT_TICKETS.value,
        SoulZoneStopReason.STORAGE_FULL.value,
        SoulZoneStopReason.STAGE_NOT_FOUND.value,
        SoulZoneStopReason.FAILED_TO_ENTER_DETAIL.value,
        SoulZoneStopReason.UNSUPPORTED_SCENE.value,
    }
)

_AWAKENING_ZONE_TERMINAL_REASONS = frozenset(
    {
        AwakeningZoneStopReason.INSUFFICIENT_STAMINA.value,
        AwakeningZoneStopReason.STAMINA_CONSUMED_LIMIT.value,
        AwakeningZoneStopReason.STAGE_NOT_FOUND.value,
        AwakeningZoneStopReason.FAILED_TO_ENTER_DETAIL.value,
        AwakeningZoneStopReason.UNSUPPORTED_SCENE.value,
    }
)

_EXPLORE_OPTION_KEYS = frozenset(
    {
        "difficulty",
        "chapters",
        "max_battles",
        "max_stamina",
        "min_stamina",
        "stop_on_full",
        "repeat",
        "buffs",
        "buff_mode",
        "entry",
        "exit_no_target",
        "retries",
        "enter_timeout",
        "timeout",
        "expected_battle_duration",
        "preset_team",
        "bonuses",
    }
)

_REALM_OPTION_KEYS = frozenset(
    {
        "rounds",
        "max_battles",
        "max_attempts",
        "refresh_on_fail",
        "auto_refresh",
        "skip_failed",
        "min_tickets",
        "retries",
        "popup_timeout",
        "timeout",
        "preset_team",
        "bonuses",
    }
)

_SOUL_ZONE_OPTION_KEYS = frozenset(
    {
        "dungeon",
        "stage",
        "max_battles",
        "max_stamina",
        "min_stamina",
        "stop_on_storage_full",
        "lock_team",
        "auto_battle",
        "max_stage_scrolls",
        "retries",
        "timeout",
        "preset_team",
        "bonuses",
    }
)

_AWAKENING_ZONE_OPTION_KEYS = frozenset(
    {
        "dungeon",
        "stage",
        "max_battles",
        "max_stamina",
        "min_stamina",
        "lock_team",
        "auto_battle",
        "max_stage_scrolls",
        "retries",
        "timeout",
        "preset_team",
        "bonuses",
    }
)

_SECRET_ZONE_OPTION_KEYS = frozenset(
    {
        "zone_name",
        "stage",
        "max_battles",
        "max_stamina",
        "min_stamina",
        "stop_on_defeat",
        "preset_team",
        "retries",
        "timeout",
    }
)

_SHIKIGAMI_CHALLENGE_OPTION_KEYS = frozenset(
    {
        "chapter_name",
        "shikigami_name",
        "max_battles",
        "min_tickets",
        "max_tickets",
        "stop_on_defeat",
        "preset_team",
        "retries",
        "timeout",
    }
)

_WANTED_QUESTS_OPTION_KEYS = frozenset(
    {
        "skip_demon_seal",
        "allow_challenge_ticket",
        "max_bounties",
        "max_battles",
        "preset_team",
        "retries",
        "timeout",
    }
)

_EQUIP_SOULS_OPTION_KEYS = frozenset(
    {
        "team",
        "group",
        "return_after",
        "max_group_scrolls",
        "max_team_scrolls",
        "retries",
        "timeout",
        "skip_if_same",
    }
)

_FARM_CYCLE_OPTION_KEYS = frozenset(
    {
        "until",
        "max_cycles",
        "target_stamina",
        "max_minutes",
        "explore_team",
        "explore_group",
        "raid_team",
        "raid_group",
        "difficulty",
        "buffs",
        "buff_mode",
        "chapters",
        "max_attempts",
        "refresh_on_fail",
        "auto_refresh",
        "min_tickets",
        "leave_tickets",
        "max_iterations",
    }
)


def _validate_option_keys(
    options: dict[str, Any], allowed: frozenset[str], owner: str
) -> None:
    unknown = [k for k in options if k not in allowed]
    if unknown:
        raise ScriptRuntimeError(
            f"{owner} got unexpected keyword argument(s): {', '.join(unknown)}"
        )

