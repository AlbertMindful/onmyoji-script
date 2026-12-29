"""Built-in safe English DSL interpreter for custom Onmyoji automation workflows.

Design goals:
- Pure English, natural readability with high-level abstractions and sensible defaults:
    farm_cycle(target_stamina=1000, buffs=["exp", "drop"], explore_team="狗粮", raid_team="突破")
- Composable task presets, reusable functions (`def`/`return`), f-strings,
  tuple unpacking, and fluent `.run()` / `.run_when()` / `.run_until()` / `.run_while()`.
- Live state variables (tickets, stamina, elapsed time, pace, win rate, active team)
  and lazy condition evaluation so expressions like `elapsed_hours >= 2` or
  `tickets_full` re-evaluate dynamically on every step.
- Sandboxed AST whitelist with cooperative pause/stop checkpoints on every step.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from datetime import datetime
import json
from pathlib import Path
import re
import time
from typing import Any, Callable, Optional

from onmyoji.dsl_frontend import (
    HighLevelSyntaxError,
    compile_high_level_dsl,
    is_high_level_dsl,
)
from onmyoji.logger import get_logger
from onmyoji.tasks import (
    AwakeningZoneConfig,
    AwakeningZoneStats,
    AwakeningZoneStopReason,
    EquipSoulsConfig,
    EquipSoulsStats,
    EquipSoulsStopReason,
    ExplorationConfig,
    ExplorationStats,
    MonsterBuff,
    RealmRaidConfig,
    RealmRaidStats,
    RealmRaidStopReason,
    SecretZoneConfig,
    SecretZoneStats,
    SecretZoneStopReason,
    ShikigamiChallengeConfig,
    ShikigamiChallengeStats,
    ShikigamiChallengeStopReason,
    SoulZoneConfig,
    SoulZoneStats,
    SoulZoneStopReason,
    StopReason,
    WantedQuestsConfig,
    WantedQuestsStats,
    WantedQuestsStopReason,
    normalize_awakening_dungeon,
    normalize_bonuses,
    normalize_soul_dungeon,
    resolve_probe_group,
)
from onmyoji.types.types import Point

logger = get_logger("dsl")

DEFAULT_SCRIPTS_FILE = Path("configs") / "custom_scripts.json"
DEFAULT_SCRIPTS_DIR = Path("configs") / "scripts"
DEFAULT_BUILTIN_SCRIPTS_DIR = Path(__file__).resolve().parent / "builtin_scripts"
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

CHINESE_SCRIPT_TEMPLATE = """\
# 中文脚本示例（全程中文输入法即可编写，按 F1 查看零基础教学）
节奏 标准
最多跑 2小时，或者花掉 1200体力，或者到 23:30 就停
至少留 300体力

# 突破券满了就自动清突破
突破券满了就：
    用 默认/结界突破 清完结界突破

# 一直循环执行
循环：
    用 默认/探索，开 经验100 金币100，刷 2章 困难探索，只打 经验和掉落
    用 御魂/魂土，刷 15场 魂土
        御魂满了就改用 默认/探索 刷困难探索，直到突破券满

# 跑完后自动收尾
结束后：
    回庭院
    关模拟器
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


class _ExploreTaskAPI:
    """Script-facing `explore` object with `.run()`, `.run_when()`, `.run_until()`, `.run_while()`, `.preset()`."""

    def __init__(
        self,
        executor: Callable[[ExplorationConfig], ExplorationStats],
        state: ScriptState,
        checkpoint_fn: Callable[[], None],
        defaults: Optional[dict[str, Any]] = None,
        on_task_finished: Optional[Callable[[], None]] = None,
    ) -> None:
        self._executor = executor
        self._state = state
        self._checkpoint = checkpoint_fn
        self._defaults: dict[str, Any] = dict(defaults or {})
        self._on_task_finished = on_task_finished

    def preset(self, **overrides: Any) -> _ExploreTaskAPI:
        """Create a reusable configured `explore` preset with bound default options."""
        _validate_option_keys(overrides, _EXPLORE_OPTION_KEYS, "explore.preset()")
        merged = {**self._defaults, **overrides}
        return _ExploreTaskAPI(
            self._executor,
            self._state,
            self._checkpoint,
            defaults=merged,
            on_task_finished=self._on_task_finished,
        )

    def _merge(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        _validate_option_keys(kwargs, _EXPLORE_OPTION_KEYS, "explore")
        return {**self._defaults, **kwargs}

    def _build_config(
        self,
        *,
        difficulty: str = "hard",
        chapters: int = 1,
        max_battles: int = 0,
        max_stamina: Optional[int] = None,
        min_stamina: int = 3,
        stop_on_full: bool = True,
        repeat: bool = True,
        buffs: Any = None,
        buff_mode: str = "any",
        entry: Optional[tuple[int, int]] = (1450, 635),
        exit_no_target: bool = True,
        retries: int = 3,
        enter_timeout: float = 25.0,
        timeout: float = 25.0,
        expected_battle_duration: float = 8.0,
        battle_duration_locked: bool = False,
        preset_team: str = "",
        bonuses: Any = None,
    ) -> ExplorationConfig:
        parsed_difficulty = _parse_difficulty(difficulty)
        parsed_max_stamina = int(max_stamina) if max_stamina is not None else None
        parsed_buffs = _parse_buffs(buffs)
        try:
            parsed_bonuses = normalize_bonuses(bonuses)
        except ValueError as exc:
            raise ScriptRuntimeError(str(exc)) from exc
        parsed_buff_mode = str(buff_mode).strip().lower()
        if parsed_buff_mode not in ("any", "all"):
            raise ScriptRuntimeError("buff_mode must be 'any' or 'all'")
        entry_pt = (
            Point(int(entry[0]), int(entry[1]))
            if isinstance(entry, (tuple, list)) and len(entry) == 2
            else None
        )

        return ExplorationConfig(
            difficulty=parsed_difficulty,  # type: ignore[arg-type]
            repeat_chapter=bool(repeat),
            chapter_entry_point=entry_pt,
            max_chapters=max(0, int(chapters)),
            max_battles=max(0, int(max_battles)),
            max_stamina_consume=parsed_max_stamina,
            min_stamina=max(0, int(min_stamina)),
            stop_on_realm_tickets_full=bool(stop_on_full),
            target_buffs=parsed_buffs,
            buff_match_mode="all" if parsed_buff_mode == "all" else "any",
            exit_when_no_target_monsters=bool(exit_no_target),
            action_retries=max(1, int(retries)),
            enter_timeout=max(1.0, float(enter_timeout)),
            scene_wait_timeout=max(1.0, float(timeout)),
            expected_battle_duration=max(1.0, float(expected_battle_duration)),
            battle_duration_locked=bool(battle_duration_locked),
            preset_team=str(preset_team or "").strip(),
            bonuses=parsed_bonuses,
        )

    def run(self, **kwargs: Any) -> TaskRunResult:
        opts = self._merge(kwargs)
        requested_team = str(opts.get("preset_team", "") or "").strip()
        effective_team = requested_team or self._state.current_team or "default"
        timing_key = f"{_parse_difficulty(opts.get('difficulty', 'hard'))}:{effective_team}"
        # 按 (难度, 阵容) 复用已校准/锁定的战斗时长，同一阵容不再重复测量
        if "expected_battle_duration" not in opts:
            cached_timing = self._state.explore_battle_timings.get(timing_key)
            if cached_timing is not None:
                opts["expected_battle_duration"] = cached_timing[0]
                opts["battle_duration_locked"] = cached_timing[1]
            elif self._state.last_explore_battle_duration is not None and not requested_team:
                opts["expected_battle_duration"] = self._state.last_explore_battle_duration
        skip_preset = bool(requested_team) and self._state.current_team == requested_team
        if skip_preset:
            opts["preset_team"] = ""
        cfg = self._build_config(**opts)
        stats = self._executor(cfg)
        reason = stats.stop_reason.value if stats.stop_reason else "completed"
        self._state.total_battles += stats.battles_completed
        self._state.stamina_consumed += stats.stamina_consumed
        self._state.last_stop_reason = reason
        if stats.final_expected_battle_duration is not None:
            self._state.last_explore_battle_duration = stats.final_expected_battle_duration
            self._state.explore_battle_timings[timing_key] = (
                stats.final_expected_battle_duration,
                bool(stats.battle_duration_locked),
            )
        if requested_team and not skip_preset and stats.stop_reason not in (
            StopReason.UNSUPPORTED_SCENE,
            StopReason.FAILED_TO_ENTER_CHAPTER,
        ):
            self._state.current_team = requested_team
        if stats.last_stamina is not None:
            self._state.stamina = stats.last_stamina
        if stats.last_realm_tickets is not None:
            self._state.tickets, self._state.ticket_cap = stats.last_realm_tickets
        if getattr(stats, "last_challenge_tickets", None) is not None:
            self._state.challenge_tickets = stats.last_challenge_tickets
        if self._on_task_finished is not None:
            self._on_task_finished()
        if stats.stop_reason in (
            StopReason.INSUFFICIENT_STAMINA,
            StopReason.STAMINA_CONSUMED_LIMIT,
        ):
            self._state.out_of_stamina = True
        return TaskRunResult(
            ran=True,
            chapters=stats.chapters_completed,
            battles=stats.battles_completed,
            stamina=stats.stamina_consumed,
            tickets=self._state.tickets,
            ticket_cap=self._state.ticket_cap,
            stop_reason=reason,
        )

    def run_when(
        self,
        condition: Optional[Callable[[], bool]] = None,
        **kwargs: Any,
    ) -> TaskRunResult:
        opts = self._merge(kwargs)
        cond_fn = condition or (
            lambda: (not self._state.tickets_full) and self._state.has_stamina
        )
        if not bool(cond_fn()):
            logger.info("[script] explore.run_when condition is False, skipping")
            return TaskRunResult(ran=False, stop_reason="condition_false")
        return self.run(**opts)

    def run_until(
        self,
        condition: Optional[Callable[[], bool]] = None,
        *,
        max_iterations: int = 200,
        **kwargs: Any,
    ) -> TaskRunResult:
        opts = self._merge(kwargs)
        cond_fn = condition or (
            lambda: self._state.tickets_full or (not self._state.has_stamina)
        )
        raw_cap = opts.get("max_stamina")
        stamina_cap = int(raw_cap) if raw_cap is not None else None
        total = TaskRunResult(ran=False)
        for _ in range(max(1, int(max_iterations))):
            self._checkpoint()
            if bool(cond_fn()):
                break
            step_opts = opts
            if stamina_cap is not None and stamina_cap > 0:
                remaining = stamina_cap - total.stamina
                if remaining <= 0:
                    total.stop_reason = StopReason.STAMINA_CONSUMED_LIMIT.value
                    break
                step_opts = {**opts, "max_stamina": remaining}
            step = self.run(**step_opts)
            total.ran = True
            total.chapters += step.chapters
            total.battles += step.battles
            total.stamina += step.stamina
            total.tickets = step.tickets
            total.ticket_cap = step.ticket_cap
            total.stop_reason = step.stop_reason
            if bool(cond_fn()):
                break
            if step.stop_reason in _EXPLORE_TERMINAL_REASONS:
                break
            if step.battles == 0 and step.chapters == 0:
                break
        return total

    def run_while(
        self,
        condition: Optional[Callable[[], bool]] = None,
        *,
        max_iterations: int = 200,
        **kwargs: Any,
    ) -> TaskRunResult:
        cond_fn = condition or (
            lambda: self._state.has_stamina and (not self._state.tickets_full)
        )
        return self.run_until(
            lambda: not bool(cond_fn()),
            max_iterations=max_iterations,
            **kwargs,
        )


class _RealmRaidTaskAPI:
    """Script-facing `realm_raid` object with `.run()`, `.run_when()`, `.run_until()`, `.run_while()`, `.preset()`."""

    def __init__(
        self,
        executor: Callable[[RealmRaidConfig], RealmRaidStats],
        state: ScriptState,
        checkpoint_fn: Callable[[], None],
        defaults: Optional[dict[str, Any]] = None,
        on_task_finished: Optional[Callable[[], None]] = None,
    ) -> None:
        self._executor = executor
        self._state = state
        self._checkpoint = checkpoint_fn
        self._defaults: dict[str, Any] = dict(defaults or {})
        self._on_task_finished = on_task_finished

    def preset(self, **overrides: Any) -> _RealmRaidTaskAPI:
        """Create a reusable configured `realm_raid` preset with bound default options."""
        _validate_option_keys(overrides, _REALM_OPTION_KEYS, "realm_raid.preset()")
        merged = {**self._defaults, **overrides}
        return _RealmRaidTaskAPI(
            self._executor,
            self._state,
            self._checkpoint,
            defaults=merged,
            on_task_finished=self._on_task_finished,
        )

    def _merge(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        _validate_option_keys(kwargs, _REALM_OPTION_KEYS, "realm_raid")
        return {**self._defaults, **kwargs}

    def _build_config(
        self,
        *,
        rounds: int = 0,
        max_battles: int = 0,
        max_attempts: int = 2,
        refresh_on_fail: bool = True,
        auto_refresh: bool = True,
        skip_failed: bool = True,
        min_tickets: int = 1,
        retries: int = 3,
        popup_timeout: float = 15.0,
        timeout: float = 25.0,
        preset_team: str = "",
        bonuses: Any = None,
    ) -> RealmRaidConfig:
        try:
            parsed_bonuses = normalize_bonuses(bonuses)
        except ValueError as exc:
            raise ScriptRuntimeError(str(exc)) from exc
        return RealmRaidConfig(
            max_rounds=max(0, int(rounds)),
            max_battles=max(0, int(max_battles)),
            max_attempts_per_target=max(1, int(max_attempts)),
            refresh_on_target_failed=bool(refresh_on_fail),
            auto_refresh=bool(auto_refresh),
            skip_failed_targets=bool(skip_failed),
            min_tickets=max(0, int(min_tickets)),
            action_retries=max(1, int(retries)),
            attack_popup_timeout=max(1.0, float(popup_timeout)),
            scene_wait_timeout=max(1.0, float(timeout)),
            preset_team=str(preset_team or "").strip(),
            bonuses=parsed_bonuses,
        )

    def run(self, **kwargs: Any) -> TaskRunResult:
        opts = self._merge(kwargs)
        requested_team = str(opts.get("preset_team", "") or "").strip()
        skip_preset = bool(requested_team) and self._state.current_team == requested_team
        if skip_preset:
            opts["preset_team"] = ""
        cfg = self._build_config(**opts)
        stats = self._executor(cfg)
        reason = stats.stop_reason.value if stats.stop_reason else "completed"
        self._state.total_battles += stats.battles_attempted
        self._state.total_wins += stats.battles_won
        self._state.total_losses += stats.battles_lost
        self._state.last_stop_reason = reason
        if requested_team and not skip_preset and stats.stop_reason is not RealmRaidStopReason.UNSUPPORTED_SCENE:
            self._state.current_team = requested_team
        if stats.last_tickets is not None:
            self._state.tickets, self._state.ticket_cap = stats.last_tickets
        elif stats.stop_reason is RealmRaidStopReason.NO_TICKETS:
            self._state.tickets = 0
        if self._on_task_finished is not None:
            self._on_task_finished()
        return TaskRunResult(
            ran=True,
            battles=stats.battles_attempted,
            wins=stats.battles_won,
            losses=stats.battles_lost,
            refreshes=stats.refreshes,
            tickets=self._state.tickets,
            ticket_cap=self._state.ticket_cap,
            stop_reason=reason,
        )

    def run_when(
        self,
        condition: Optional[Callable[[], bool]] = None,
        **kwargs: Any,
    ) -> TaskRunResult:
        opts = self._merge(kwargs)
        cond_fn = condition or (lambda: self._state.has_tickets)
        if not bool(cond_fn()):
            logger.info("[script] realm_raid.run_when condition is False, skipping")
            return TaskRunResult(ran=False, stop_reason="condition_false")
        return self.run(**opts)

    def run_until(
        self,
        condition: Optional[Callable[[], bool]] = None,
        *,
        max_iterations: int = 200,
        **kwargs: Any,
    ) -> TaskRunResult:
        opts = self._merge(kwargs)
        cond_fn = condition or (lambda: self._state.tickets_empty)
        rounds = opts.get("rounds", None)
        max_battles = opts.get("max_battles", 0)
        # Default to 1 round per step when neither rounds nor max_battles is fixed
        step_rounds = 1 if (rounds is None and max_battles == 0) else (rounds or 0)
        step_opts = {**opts, "rounds": step_rounds}

        total = TaskRunResult(ran=False)
        for _ in range(max(1, int(max_iterations))):
            self._checkpoint()
            if bool(cond_fn()):
                break
            step = self.run(**step_opts)
            total.ran = True
            total.battles += step.battles
            total.wins += step.wins
            total.losses += step.losses
            total.refreshes += step.refreshes
            total.tickets = step.tickets
            total.ticket_cap = step.ticket_cap
            total.stop_reason = step.stop_reason
            if bool(cond_fn()):
                break
            if step.stop_reason in _REALM_TERMINAL_REASONS:
                break
            if step.battles == 0:
                break
        return total

    def run_while(
        self,
        condition: Optional[Callable[[], bool]] = None,
        *,
        max_iterations: int = 200,
        **kwargs: Any,
    ) -> TaskRunResult:
        cond_fn = condition or (lambda: self._state.has_tickets)
        return self.run_until(
            lambda: not bool(cond_fn()),
            max_iterations=max_iterations,
            **kwargs,
        )


class _SoulZoneTaskAPI:
    """Script-facing `soul_zone` object with `.run()`, `.run_when()`, `.run_until()`, `.run_while()`, `.preset()`."""

    def __init__(
        self,
        executor: Optional[Callable[[SoulZoneConfig], SoulZoneStats]],
        state: ScriptState,
        checkpoint_fn: Callable[[], None],
        defaults: Optional[dict[str, Any]] = None,
        on_task_finished: Optional[Callable[[], None]] = None,
    ) -> None:
        self._executor = executor
        self._state = state
        self._checkpoint = checkpoint_fn
        self._defaults: dict[str, Any] = dict(defaults or {})
        self._on_task_finished = on_task_finished

    def preset(self, **overrides: Any) -> _SoulZoneTaskAPI:
        """Create a reusable configured `soul_zone` preset with bound default options."""
        _validate_option_keys(overrides, _SOUL_ZONE_OPTION_KEYS, "soul_zone.preset()")
        merged = {**self._defaults, **overrides}
        return _SoulZoneTaskAPI(
            self._executor,
            self._state,
            self._checkpoint,
            defaults=merged,
            on_task_finished=self._on_task_finished,
        )

    def _merge(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        _validate_option_keys(kwargs, _SOUL_ZONE_OPTION_KEYS, "soul_zone")
        return {**self._defaults, **kwargs}

    def _build_config(
        self,
        *,
        dungeon: str = "orochi",
        stage: str = "",
        max_battles: int = 1,
        max_stamina: Optional[int] = None,
        min_stamina: int = 12,
        stop_on_storage_full: bool = True,
        lock_team: bool = True,
        auto_battle: bool = True,
        max_stage_scrolls: int = 5,
        retries: int = 3,
        timeout: float = 25.0,
        preset_team: str = "",
        bonuses: Any = None,
    ) -> SoulZoneConfig:
        try:
            parsed_dungeon = normalize_soul_dungeon(dungeon)
            parsed_bonuses = normalize_bonuses(bonuses)
        except ValueError as exc:
            raise ScriptRuntimeError(str(exc)) from exc
        resolved_stage = str(stage or "").strip() or parsed_dungeon.default_stage
        parsed_max_stamina = int(max_stamina) if max_stamina is not None else None
        return SoulZoneConfig(
            dungeon=parsed_dungeon,
            stage=resolved_stage,
            max_battles=max(0, int(max_battles)),
            max_stamina_consume=parsed_max_stamina,
            min_stamina=max(0, int(min_stamina)),
            stop_on_storage_full=bool(stop_on_storage_full),
            ensure_team_locked=bool(lock_team),
            ensure_auto_battle=bool(auto_battle),
            max_stage_scrolls=max(0, int(max_stage_scrolls)),
            action_retries=max(1, int(retries)),
            scene_wait_timeout=max(1.0, float(timeout)),
            preset_team=str(preset_team or "").strip(),
            bonuses=parsed_bonuses,
        )

    def run(self, **kwargs: Any) -> TaskRunResult:
        self._checkpoint()
        if self._executor is None:
            raise ScriptRuntimeError("soul_zone is not configured in this runtime")
        opts = self._merge(kwargs)
        requested_team = str(opts.get("preset_team", "") or "").strip()
        skip_preset = bool(requested_team) and self._state.current_team == requested_team
        if skip_preset:
            opts["preset_team"] = ""
        cfg = self._build_config(**opts)
        stats = self._executor(cfg)
        reason = stats.stop_reason.value if stats.stop_reason else "completed"
        self._state.total_battles += stats.battles_completed
        self._state.total_losses += stats.battles_lost
        self._state.stamina_consumed += stats.stamina_consumed
        self._state.last_stop_reason = reason
        if requested_team and not skip_preset and stats.stop_reason is not SoulZoneStopReason.UNSUPPORTED_SCENE:
            self._state.current_team = requested_team
        if stats.last_stamina is not None:
            self._state.stamina = stats.last_stamina
        if getattr(stats, "last_storage", None) is not None:
            self._state.orochi_scales, self._state.orochi_scales_cap = stats.last_storage
        if getattr(stats, "last_golden_scales", None) is not None:
            self._state.golden_scales = stats.last_golden_scales
        if self._on_task_finished is not None:
            self._on_task_finished()
        if stats.stop_reason in (
            SoulZoneStopReason.INSUFFICIENT_STAMINA,
            SoulZoneStopReason.STAMINA_CONSUMED_LIMIT,
        ):
            self._state.out_of_stamina = True
        return TaskRunResult(
            ran=True,
            battles=stats.battles_completed,
            losses=stats.battles_lost,
            stamina=stats.stamina_consumed,
            stop_reason=reason,
        )

    def run_when(
        self,
        condition: Optional[Callable[[], bool]] = None,
        **kwargs: Any,
    ) -> TaskRunResult:
        opts = self._merge(kwargs)
        cond_fn = condition or (lambda: self._state.has_stamina)
        if not bool(cond_fn()):
            logger.info("[script] soul_zone.run_when condition is False, skipping")
            return TaskRunResult(ran=False, stop_reason="condition_false")
        return self.run(**opts)

    def run_until(
        self,
        condition: Optional[Callable[[], bool]] = None,
        *,
        max_iterations: int = 200,
        **kwargs: Any,
    ) -> TaskRunResult:
        opts = self._merge(kwargs)
        cond_fn = condition or (lambda: not self._state.has_stamina)
        raw_cap = opts.get("max_stamina")
        stamina_cap = int(raw_cap) if raw_cap is not None else None
        total = TaskRunResult(ran=False)
        for _ in range(max(1, int(max_iterations))):
            self._checkpoint()
            if bool(cond_fn()):
                break
            step_opts = opts
            if stamina_cap is not None and stamina_cap > 0:
                remaining = stamina_cap - total.stamina
                if remaining <= 0:
                    total.stop_reason = SoulZoneStopReason.STAMINA_CONSUMED_LIMIT.value
                    break
                step_opts = {**opts, "max_stamina": remaining}
            step = self.run(**step_opts)
            total.ran = True
            total.battles += step.battles
            total.losses += step.losses
            total.stamina += step.stamina
            total.stop_reason = step.stop_reason
            if bool(cond_fn()):
                break
            if step.stop_reason in _SOUL_ZONE_TERMINAL_REASONS:
                break
            if step.battles == 0:
                break
        return total

    def run_while(
        self,
        condition: Optional[Callable[[], bool]] = None,
        *,
        max_iterations: int = 200,
        **kwargs: Any,
    ) -> TaskRunResult:
        cond_fn = condition or (lambda: self._state.has_stamina)
        return self.run_until(
            lambda: not bool(cond_fn()),
            max_iterations=max_iterations,
            **kwargs,
        )


class _AwakeningZoneTaskAPI:
    """Script-facing `awakening_zone` object with `.run()`, `.run_when()`, `.run_until()`, `.run_while()`, `.preset()`."""

    def __init__(
        self,
        executor: Optional[Callable[[AwakeningZoneConfig], AwakeningZoneStats]],
        state: ScriptState,
        checkpoint_fn: Callable[[], None],
        defaults: Optional[dict[str, Any]] = None,
        on_task_finished: Optional[Callable[[], None]] = None,
    ) -> None:
        self._executor = executor
        self._state = state
        self._checkpoint = checkpoint_fn
        self._defaults: dict[str, Any] = dict(defaults or {})
        self._on_task_finished = on_task_finished

    def preset(self, **overrides: Any) -> _AwakeningZoneTaskAPI:
        """Create a reusable configured `awakening_zone` preset with bound default options."""
        _validate_option_keys(
            overrides, _AWAKENING_ZONE_OPTION_KEYS, "awakening_zone.preset()"
        )
        merged = {**self._defaults, **overrides}
        return _AwakeningZoneTaskAPI(
            self._executor,
            self._state,
            self._checkpoint,
            defaults=merged,
            on_task_finished=self._on_task_finished,
        )

    def _merge(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        _validate_option_keys(kwargs, _AWAKENING_ZONE_OPTION_KEYS, "awakening_zone")
        return {**self._defaults, **kwargs}

    def _build_config(
        self,
        *,
        dungeon: str = "fire",
        stage: str = "拾层",
        max_battles: int = 1,
        max_stamina: Optional[int] = None,
        min_stamina: int = 6,
        lock_team: bool = True,
        auto_battle: bool = True,
        max_stage_scrolls: int = 4,
        retries: int = 3,
        timeout: float = 25.0,
        preset_team: str = "",
        bonuses: Any = None,
    ) -> AwakeningZoneConfig:
        try:
            parsed_dungeon = normalize_awakening_dungeon(dungeon)
            parsed_bonuses = normalize_bonuses(bonuses)
        except ValueError as exc:
            raise ScriptRuntimeError(str(exc)) from exc
        resolved_stage = str(stage or "").strip() or "拾层"
        parsed_max_stamina = int(max_stamina) if max_stamina is not None else None
        return AwakeningZoneConfig(
            dungeon=parsed_dungeon,
            stage=resolved_stage,
            max_battles=max(0, int(max_battles)),
            max_stamina_consume=parsed_max_stamina,
            min_stamina=max(0, int(min_stamina)),
            ensure_team_locked=bool(lock_team),
            ensure_auto_battle=bool(auto_battle),
            max_stage_scrolls=max(0, int(max_stage_scrolls)),
            action_retries=max(1, int(retries)),
            scene_wait_timeout=max(1.0, float(timeout)),
            preset_team=str(preset_team or "").strip(),
            bonuses=parsed_bonuses,
        )

    def run(self, **kwargs: Any) -> TaskRunResult:
        self._checkpoint()
        if self._executor is None:
            raise ScriptRuntimeError(
                "awakening_zone is not configured in this runtime"
            )
        opts = self._merge(kwargs)
        requested_team = str(opts.get("preset_team", "") or "").strip()
        skip_preset = bool(requested_team) and self._state.current_team == requested_team
        if skip_preset:
            opts["preset_team"] = ""
        cfg = self._build_config(**opts)
        stats = self._executor(cfg)
        reason = stats.stop_reason.value if stats.stop_reason else "completed"
        self._state.total_battles += stats.battles_completed
        self._state.total_losses += stats.battles_lost
        self._state.stamina_consumed += stats.stamina_consumed
        self._state.last_stop_reason = reason
        if (
            requested_team
            and not skip_preset
            and stats.stop_reason is not AwakeningZoneStopReason.UNSUPPORTED_SCENE
        ):
            self._state.current_team = requested_team
        if stats.last_stamina is not None:
            self._state.stamina = stats.last_stamina
        if getattr(stats, "last_materials", None) is not None:
            elem_key = cfg.dungeon.value
            prev = self._state.awakening_materials.get(elem_key, (None, None, None))
            h, m, l = stats.last_materials
            self._state.awakening_materials[elem_key] = (
                h if h is not None else prev[0],
                m if m is not None else prev[1],
                l if l is not None else prev[2],
            )
            self._state.last_awakening_element = elem_key
        if self._on_task_finished is not None:
            self._on_task_finished()
        if stats.stop_reason in (
            AwakeningZoneStopReason.INSUFFICIENT_STAMINA,
            AwakeningZoneStopReason.STAMINA_CONSUMED_LIMIT,
        ):
            self._state.out_of_stamina = True
        return TaskRunResult(
            ran=True,
            battles=stats.battles_completed,
            losses=stats.battles_lost,
            stamina=stats.stamina_consumed,
            stop_reason=reason,
        )

    def run_when(
        self,
        condition: Optional[Callable[[], bool]] = None,
        **kwargs: Any,
    ) -> TaskRunResult:
        opts = self._merge(kwargs)
        cond_fn = condition or (lambda: self._state.has_stamina)
        if not bool(cond_fn()):
            logger.info("[script] awakening_zone.run_when condition is False, skipping")
            return TaskRunResult(ran=False, stop_reason="condition_false")
        return self.run(**opts)

    def run_until(
        self,
        condition: Optional[Callable[[], bool]] = None,
        *,
        max_iterations: int = 200,
        **kwargs: Any,
    ) -> TaskRunResult:
        opts = self._merge(kwargs)
        cond_fn = condition or (lambda: not self._state.has_stamina)
        raw_cap = opts.get("max_stamina")
        stamina_cap = int(raw_cap) if raw_cap is not None else None
        total = TaskRunResult(ran=False)
        for _ in range(max(1, int(max_iterations))):
            self._checkpoint()
            if bool(cond_fn()):
                break
            step_opts = opts
            if stamina_cap is not None and stamina_cap > 0:
                remaining = stamina_cap - total.stamina
                if remaining <= 0:
                    total.stop_reason = (
                        AwakeningZoneStopReason.STAMINA_CONSUMED_LIMIT.value
                    )
                    break
                step_opts = {**opts, "max_stamina": remaining}
            step = self.run(**step_opts)
            total.ran = True
            total.battles += step.battles
            total.losses += step.losses
            total.stamina += step.stamina
            total.stop_reason = step.stop_reason
            if bool(cond_fn()):
                break
            if step.stop_reason in _AWAKENING_ZONE_TERMINAL_REASONS:
                break
            if step.battles == 0:
                break
        return total

    def run_while(
        self,
        condition: Optional[Callable[[], bool]] = None,
        *,
        max_iterations: int = 200,
        **kwargs: Any,
    ) -> TaskRunResult:
        cond_fn = condition or (lambda: self._state.has_stamina)
        return self.run_until(
            lambda: not bool(cond_fn()),
            max_iterations=max_iterations,
            **kwargs,
        )


class _SecretZoneTaskAPI:
    """Script-facing `secret_zone` object with `.run()` and `.preset()`."""

    def __init__(
        self,
        executor: Optional[Callable[[SecretZoneConfig], SecretZoneStats]],
        state: ScriptState,
        checkpoint: Callable[[], None],
        defaults: Optional[dict[str, Any]] = None,
        on_task_finished: Optional[Callable[[], None]] = None,
    ) -> None:
        self._executor = executor
        self._state = state
        self._checkpoint = checkpoint
        self._defaults: dict[str, Any] = dict(defaults or {})
        self._on_task_finished = on_task_finished

    def preset(self, **overrides: Any) -> _SecretZoneTaskAPI:
        _validate_option_keys(overrides, _SECRET_ZONE_OPTION_KEYS, "secret_zone.preset()")
        merged = {**self._defaults, **overrides}
        return _SecretZoneTaskAPI(
            self._executor,
            self._state,
            self._checkpoint,
            merged,
            on_task_finished=self._on_task_finished,
        )

    def run(self, **kwargs: Any) -> TaskRunResult:
        _validate_option_keys(kwargs, _SECRET_ZONE_OPTION_KEYS, "secret_zone")
        merged = {**self._defaults, **kwargs}
        self._checkpoint()
        if self._executor is None:
            raise ScriptRuntimeError("secret_zone is not configured in this runtime")
        cfg = SecretZoneConfig(
            zone_name=str(merged.get("zone_name", "")),
            stage=str(merged.get("stage", "")),
            max_battles=int(merged.get("max_battles", 10)),
            max_stamina_consume=(
                int(merged["max_stamina"]) if merged.get("max_stamina") is not None else None
            ),
            min_stamina=int(merged.get("min_stamina", 3)),
            stop_on_defeat=bool(merged.get("stop_on_defeat", True)),
            preset_team=str(merged.get("preset_team", "")),
            action_retries=int(merged.get("retries", 3)),
            scene_wait_timeout=float(merged.get("timeout", 12.0)),
        )
        stats = self._executor(cfg)
        reason = stats.stop_reason.value if stats.stop_reason else "completed"
        self._state.total_battles += stats.battles_completed
        self._state.total_losses += stats.battles_lost
        self._state.stamina_consumed += stats.stamina_consumed
        self._state.last_stop_reason = reason
        if stats.last_stamina is not None:
            self._state.stamina = stats.last_stamina
        if self._on_task_finished is not None:
            self._on_task_finished()
        return TaskRunResult(
            ran=True,
            battles=stats.battles_completed,
            losses=stats.battles_lost,
            stamina=stats.stamina_consumed,
            stop_reason=reason,
        )


class _ShikigamiChallengeTaskAPI:
    """Script-facing `shikigami_challenge` object with `.run()` and `.preset()`."""

    def __init__(
        self,
        executor: Optional[Callable[[ShikigamiChallengeConfig], ShikigamiChallengeStats]],
        state: ScriptState,
        checkpoint: Callable[[], None],
        defaults: Optional[dict[str, Any]] = None,
        on_task_finished: Optional[Callable[[], None]] = None,
    ) -> None:
        self._executor = executor
        self._state = state
        self._checkpoint = checkpoint
        self._defaults: dict[str, Any] = dict(defaults or {})
        self._on_task_finished = on_task_finished

    def preset(self, **overrides: Any) -> _ShikigamiChallengeTaskAPI:
        _validate_option_keys(
            overrides, _SHIKIGAMI_CHALLENGE_OPTION_KEYS, "shikigami_challenge.preset()"
        )
        merged = {**self._defaults, **overrides}
        return _ShikigamiChallengeTaskAPI(
            self._executor,
            self._state,
            self._checkpoint,
            merged,
            on_task_finished=self._on_task_finished,
        )

    def run(self, **kwargs: Any) -> TaskRunResult:
        _validate_option_keys(
            kwargs, _SHIKIGAMI_CHALLENGE_OPTION_KEYS, "shikigami_challenge"
        )
        merged = {**self._defaults, **kwargs}
        self._checkpoint()
        if self._executor is None:
            raise ScriptRuntimeError("shikigami_challenge is not configured in this runtime")
        cfg = ShikigamiChallengeConfig(
            chapter_name=str(merged.get("chapter_name", "")),
            shikigami_name=str(merged.get("shikigami_name", "")),
            max_battles=int(merged.get("max_battles", 1)),
            min_tickets=int(merged.get("min_tickets", 1)),
            max_tickets_consume=(
                int(merged["max_tickets"]) if merged.get("max_tickets") is not None else None
            ),
            stop_on_defeat=bool(merged.get("stop_on_defeat", True)),
            preset_team=str(merged.get("preset_team", "")),
            action_retries=int(merged.get("retries", 3)),
            scene_wait_timeout=float(merged.get("timeout", 12.0)),
        )
        stats = self._executor(cfg)
        reason = stats.stop_reason.value if stats.stop_reason else "completed"
        self._state.total_battles += stats.battles_completed
        self._state.total_losses += stats.battles_lost
        self._state.last_stop_reason = reason
        if getattr(stats, "last_tickets", None) is not None:
            self._state.challenge_tickets = stats.last_tickets
        if self._on_task_finished is not None:
            self._on_task_finished()
        return TaskRunResult(
            ran=True,
            battles=stats.battles_completed,
            losses=stats.battles_lost,
            stop_reason=reason,
        )


class _WantedQuestsTaskAPI:
    """Script-facing `wanted_quests` object with `.run()` and `.preset()`."""

    def __init__(
        self,
        executor: Optional[Callable[[WantedQuestsConfig], WantedQuestsStats]],
        state: ScriptState,
        checkpoint: Callable[[], None],
        defaults: Optional[dict[str, Any]] = None,
        on_task_finished: Optional[Callable[[], None]] = None,
    ) -> None:
        self._executor = executor
        self._state = state
        self._checkpoint = checkpoint
        self._defaults: dict[str, Any] = dict(defaults or {})
        self._on_task_finished = on_task_finished

    def preset(self, **overrides: Any) -> _WantedQuestsTaskAPI:
        _validate_option_keys(overrides, _WANTED_QUESTS_OPTION_KEYS, "wanted_quests.preset()")
        merged = {**self._defaults, **overrides}
        return _WantedQuestsTaskAPI(
            self._executor,
            self._state,
            self._checkpoint,
            merged,
            on_task_finished=self._on_task_finished,
        )

    def run(self, **kwargs: Any) -> TaskRunResult:
        _validate_option_keys(kwargs, _WANTED_QUESTS_OPTION_KEYS, "wanted_quests")
        merged = {**self._defaults, **kwargs}
        self._checkpoint()
        if self._executor is None:
            raise ScriptRuntimeError("wanted_quests is not configured in this runtime")
        cfg = WantedQuestsConfig(
            skip_demon_seal=bool(merged.get("skip_demon_seal", True)),
            allow_challenge_ticket=bool(merged.get("allow_challenge_ticket", True)),
            max_bounties=int(merged.get("max_bounties", 4)),
            max_battles=int(merged.get("max_battles", 0)),
            preset_team=str(merged.get("preset_team", "")),
            action_retries=int(merged.get("retries", 3)),
            scene_wait_timeout=float(merged.get("timeout", 12.0)),
        )
        stats = self._executor(cfg)
        reason = stats.stop_reason.value if stats.stop_reason else "completed"
        self._state.total_battles += stats.battles_completed
        self._state.total_losses += stats.battles_lost
        self._state.stamina_consumed += stats.stamina_consumed
        self._state.last_stop_reason = reason
        if self._on_task_finished is not None:
            self._on_task_finished()
        return TaskRunResult(
            ran=True,
            battles=stats.battles_completed,
            losses=stats.battles_lost,
            stamina=stats.stamina_consumed,
            stop_reason=reason,
        )


class _EquipSoulsTaskAPI:
    """Script-facing `equip_souls` object with `.run()`, `.use()`, `.ensure()`, `.run_when()`, `.preset()`."""

    def __init__(
        self,
        executor: Optional[Callable[[EquipSoulsConfig], EquipSoulsStats]],
        state: ScriptState,
        checkpoint_fn: Callable[[], None],
        defaults: Optional[dict[str, Any]] = None,
    ) -> None:
        self._executor = executor
        self._state = state
        self._checkpoint = checkpoint_fn
        self._defaults: dict[str, Any] = dict(defaults or {})

    def preset(self, team: Optional[str] = None, **overrides: Any) -> _EquipSoulsTaskAPI:
        """Create a reusable configured `equip_souls` preset."""
        if team is not None:
            if "team" in overrides:
                raise ScriptRuntimeError("equip_souls.preset() received duplicate 'team' argument")
            overrides["team"] = team
        _validate_option_keys(overrides, _EQUIP_SOULS_OPTION_KEYS, "equip_souls.preset()")
        merged = {**self._defaults, **overrides}
        return _EquipSoulsTaskAPI(
            self._executor, self._state, self._checkpoint, defaults=merged
        )

    def _resolve_options(
        self, team: Optional[str], kwargs: dict[str, Any]
    ) -> dict[str, Any]:
        opts = dict(kwargs)
        if team is not None:
            if "team" in opts:
                raise ScriptRuntimeError("equip_souls received duplicate 'team' argument")
            opts["team"] = team
        _validate_option_keys(opts, _EQUIP_SOULS_OPTION_KEYS, "equip_souls")
        return {**self._defaults, **opts}

    def run(self, team: Optional[str] = None, **kwargs: Any) -> TaskRunResult:
        self._checkpoint()
        opts = self._resolve_options(team, kwargs)
        team_name = str(opts.get("team", "") or "").strip()
        group_name = str(opts.get("group", "") or "").strip()
        if not group_name and "/" in team_name:
            parts = team_name.split("/", 1)
            if parts[0].strip() and parts[1].strip():
                group_name, team_name = parts[0].strip(), parts[1].strip()
        return_after = bool(opts.get("return_after", True))
        max_group_scrolls = max(0, int(opts.get("max_group_scrolls", 4)))
        max_team_scrolls = max(0, int(opts.get("max_team_scrolls", 6)))
        skip_if_same = bool(opts.get("skip_if_same", False))

        if not team_name:
            raise ScriptRuntimeError("equip_souls requires a non-empty team name")

        if (
            skip_if_same
            and self._state.current_team == team_name
            and (not group_name or self._state.current_group == group_name)
        ):
            logger.info("[script] equip_souls already on team '%s', skipping", team_name)
            return TaskRunResult(
                ran=False,
                team=self._state.current_team,
                group=self._state.current_group,
                stop_reason=EquipSoulsStopReason.ALREADY_EQUIPPED.value,
            )

        if self._executor is None:
            raise ScriptRuntimeError("equip_souls is not configured in this runtime")

        cfg = EquipSoulsConfig(
            team_name=team_name,
            group_name=group_name,
            return_after_equip=return_after,
            max_group_scrolls=max_group_scrolls,
            max_team_scrolls=max_team_scrolls,
            action_retries=max(1, int(opts.get("retries", 3))),
            scene_wait_timeout=max(1.0, float(opts.get("timeout", 15.0))),
        )
        stats = self._executor(cfg)
        reason = stats.stop_reason.value if stats.stop_reason else "completed"
        self._state.last_stop_reason = reason
        matched_team = stats.matched_team or team_name
        matched_group = stats.matched_group or group_name
        if stats.equipped or stats.stop_reason in (
            EquipSoulsStopReason.EQUIPPED,
            EquipSoulsStopReason.ALREADY_EQUIPPED,
        ):
            self._state.current_team = matched_team
            if matched_group:
                self._state.current_group = matched_group
        return TaskRunResult(
            ran=True,
            team=matched_team,
            group=matched_group,
            stop_reason=reason,
        )

    def use(self, team: Optional[str] = None, **kwargs: Any) -> TaskRunResult:
        """Alias for `.run(team, ...)` for concise readable scripts."""
        return self.run(team, **kwargs)

    def ensure(self, team: Optional[str] = None, **kwargs: Any) -> TaskRunResult:
        """Equip `team` only if it is not already the currently equipped team."""
        kwargs.setdefault("skip_if_same", True)
        return self.run(team, **kwargs)

    def run_when(
        self,
        condition: Optional[Callable[[], bool]] = None,
        team: Optional[str] = None,
        **kwargs: Any,
    ) -> TaskRunResult:
        opts = self._resolve_options(team, kwargs)
        target_team = str(opts.get("team", "") or "").strip()
        cond_fn = condition or (
            lambda: (not target_team) or self._state.current_team != target_team
        )
        if not bool(cond_fn()):
            logger.info("[script] equip_souls.run_when condition is False, skipping")
            return TaskRunResult(ran=False, stop_reason="condition_false")
        return self.run(**opts)


class _UserFunction:
    """User-defined function created via `def name(args): ...` inside a DSL script."""

    def __init__(
        self,
        name: str,
        params: list[str],
        defaults: dict[str, Any],
        body: list[ast.stmt],
        interpreter: ScriptInterpreter,
    ) -> None:
        self.name = name
        self.params = params
        self.defaults = defaults
        self.body = body
        self._interp = interpreter

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        if len(self._interp._frame_stack) >= self._interp._max_call_depth:
            raise ScriptRuntimeError(
                f"Maximum function call depth ({self._interp._max_call_depth}) exceeded in {self.name}()"
            )
        if len(args) > len(self.params):
            raise ScriptRuntimeError(
                f"{self.name}() takes at most {len(self.params)} positional arguments ({len(args)} given)"
            )
        local_env: dict[str, Any] = {}
        for p_name, val in zip(self.params, args):
            local_env[p_name] = val
        for k, v in kwargs.items():
            if k not in self.params:
                raise ScriptRuntimeError(
                    f"{self.name}() got an unexpected keyword argument {k!r}"
                )
            if k in local_env:
                raise ScriptRuntimeError(
                    f"{self.name}() got multiple values for argument {k!r}"
                )
            local_env[k] = v
        for p_name in self.params:
            if p_name not in local_env:
                if p_name in self.defaults:
                    local_env[p_name] = self.defaults[p_name]
                else:
                    raise ScriptRuntimeError(
                        f"{self.name}() missing required argument: {p_name!r}"
                    )

        self._interp._frame_stack.append(local_env)
        self._interp._cond_stack.append({})
        try:
            self._interp._exec_block(self.body)
        except _ReturnSignal as ret:
            return ret.value
        finally:
            self._interp._frame_stack.pop()
            self._interp._cond_stack.pop()
        return None


_ALLOWED_AST_NODES = (
    ast.Module,
    ast.Expr,
    ast.Assign,
    ast.AugAssign,
    ast.If,
    ast.While,
    ast.For,
    ast.Break,
    ast.Continue,
    ast.Pass,
    ast.Try,
    ast.FunctionDef,
    ast.arguments,
    ast.arg,
    ast.Return,
    ast.Name,
    ast.Load,
    ast.Store,
    ast.Constant,
    ast.JoinedStr,
    ast.FormattedValue,
    ast.List,
    ast.Tuple,
    ast.Dict,
    ast.Set,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.comprehension,
    ast.BinOp,
    ast.UnaryOp,
    ast.BoolOp,
    ast.Compare,
    ast.Call,
    ast.Attribute,
    ast.Subscript,
    ast.Slice,
    ast.keyword,
    ast.IfExp,
    # Math operators
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.FloorDiv,
    ast.Mod,
    ast.UAdd,
    ast.USub,
    # English logical operators (and / or / not)
    ast.And,
    ast.Or,
    ast.Not,
    # Comparisons
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.In,
    ast.NotIn,
    ast.Is,
    ast.IsNot,
)


@dataclass(frozen=True)
class _StaticFuncSig:
    params: tuple[str, ...]
    required_count: int


@dataclass(frozen=True)
class _StaticPresetBinding:
    task_type: str  # "explore" | "realm_raid" | "equip_souls"
    bound_team: bool = False


# Built-in top-level callable specs: (min_pos, max_pos, allowed_kwargs, positional_param_names)
_BUILTIN_CALL_SPECS: dict[
    str, tuple[int, Optional[int], frozenset[str], tuple[str, ...]]
] = {
    "param": (1, 2, frozenset({"name", "default"}), ("name", "default")),
    "return_courtyard": (0, 0, frozenset(), ()),
    "shutdown_emulator": (0, 0, frozenset(), ()),
    "set_schedule": (1, 1, frozenset({"profile"}), ("profile",)),
    "schedule": (1, 1, frozenset({"profile"}), ("profile",)),
    "after": (1, 1, frozenset({"time"}), ("time",)),
    "before": (1, 1, frozenset({"time"}), ("time",)),
    "between": (2, 2, frozenset({"start", "end"}), ("start", "end")),
    "refresh": (0, 1, frozenset({"target"}), ("target",)),
    "wait": (0, 1, frozenset({"seconds"}), ("seconds",)),
    "stop": (0, 1, frozenset({"reason"}), ("reason",)),
    "log": (0, None, frozenset(), ()),
    "range": (1, 3, frozenset(), ("start_or_stop", "stop", "step")),
    "len": (1, 1, frozenset(), ("obj",)),
    "abs": (1, 1, frozenset(), ("x",)),
    "round": (1, 2, frozenset({"ndigits"}), ("number", "ndigits")),
    "sum": (1, 2, frozenset({"start"}), ("iterable", "start")),
    "any": (1, 1, frozenset(), ("iterable",)),
    "all": (1, 1, frozenset(), ("iterable",)),
    "min": (1, None, frozenset(), ("value",)),
    "max": (1, None, frozenset(), ("value",)),
    "enumerate": (1, 2, frozenset({"start"}), ("iterable", "start")),
    "zip": (0, None, frozenset(), ()),
    "sorted": (1, 1, frozenset({"reverse"}), ("iterable",)),
    "int": (0, 2, frozenset(), ("x", "base")),
    "float": (0, 1, frozenset(), ("x",)),
    "str": (0, 1, frozenset(), ("x",)),
    "bool": (0, 1, frozenset(), ("x",)),
}


def _line_prefix(node: ast.AST) -> str:
    lineno = getattr(node, "lineno", None)
    return f"Line {lineno}: " if lineno else ""


def _check_keywords_no_star(call: ast.Call) -> dict[str, ast.expr]:
    prefix = _line_prefix(call)
    kw_map: dict[str, ast.expr] = {}
    for kw in call.keywords:
        if kw.arg is None:
            raise ScriptSyntaxError(f"{prefix}**kwargs unpacking is not supported")
        if kw.arg in kw_map:
            raise ScriptSyntaxError(f"{prefix}Duplicate keyword argument: {kw.arg!r}")
        kw_map[kw.arg] = kw.value
    return kw_map


def _is_empty_str_literal(expr: ast.expr) -> bool:
    return isinstance(expr, ast.Constant) and isinstance(expr.value, str) and not expr.value.strip()


def _check_task_method_call(
    call: ast.Call,
    display_obj: str,
    task_type: str,
    bound_team: bool,
    method: str,
    kw_map: dict[str, ast.expr],
) -> None:
    prefix = _line_prefix(call)
    callee = f"{display_obj}.{method}()"
    n_pos = len(call.args)

    if task_type in (
        "explore",
        "realm_raid",
        "soul_zone",
        "awakening_zone",
        "secret_zone",
        "shikigami_challenge",
        "wanted_quests",
    ):
        if task_type == "explore":
            opt_keys = _EXPLORE_OPTION_KEYS
        elif task_type == "realm_raid":
            opt_keys = _REALM_OPTION_KEYS
        elif task_type == "soul_zone":
            opt_keys = _SOUL_ZONE_OPTION_KEYS
        elif task_type == "awakening_zone":
            opt_keys = _AWAKENING_ZONE_OPTION_KEYS
        elif task_type == "secret_zone":
            opt_keys = _SECRET_ZONE_OPTION_KEYS
        elif task_type == "shikigami_challenge":
            opt_keys = _SHIKIGAMI_CHALLENGE_OPTION_KEYS
        else:
            opt_keys = _WANTED_QUESTS_OPTION_KEYS
        if method in ("run", "preset"):
            if n_pos > 0:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} does not accept positional arguments (use keyword arguments)"
                )
            unknown = [k for k in kw_map if k not in opt_keys]
            if unknown:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} got unexpected keyword argument(s): {', '.join(unknown)}"
                )
            return
        if method in ("run_when", "run_until", "run_while"):
            if n_pos > 1:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} accepts at most 1 positional condition argument ({n_pos} given)"
                )
            if n_pos == 1 and "condition" in kw_map:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} received duplicate 'condition' argument"
                )
            allowed = opt_keys | {"condition"}
            if method in ("run_until", "run_while"):
                allowed = allowed | {"max_iterations"}
            unknown = [k for k in kw_map if k not in allowed]
            if unknown:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} got unexpected keyword argument(s): {', '.join(unknown)}"
                )
            return
        raise ScriptSyntaxError(f"{prefix}{display_obj} has no method {method!r}")

    if task_type == "equip_souls":
        if method in ("run", "use", "ensure", "preset"):
            if n_pos > 1:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} accepts at most 1 positional argument 'team' ({n_pos} given)"
                )
            if n_pos == 1 and "team" in kw_map:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} received duplicate 'team' argument"
                )
            unknown = [k for k in kw_map if k not in _EQUIP_SOULS_OPTION_KEYS]
            if unknown:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} got unexpected keyword argument(s): {', '.join(unknown)}"
                )
            team_expr = call.args[0] if n_pos == 1 else kw_map.get("team")
            if method != "preset":
                if team_expr is None and not bound_team:
                    raise ScriptSyntaxError(
                        f"{prefix}{callee} missing required argument: 'team'"
                    )
                if team_expr is not None and _is_empty_str_literal(team_expr):
                    raise ScriptSyntaxError(
                        f"{prefix}{callee} requires a non-empty 'team' argument"
                    )
            return
        if method == "run_when":
            if n_pos > 2:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} accepts at most 2 positional arguments (condition, team)"
                )
            if n_pos >= 1 and "condition" in kw_map:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} received duplicate 'condition' argument"
                )
            if n_pos >= 2 and "team" in kw_map:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} received duplicate 'team' argument"
                )
            allowed = _EQUIP_SOULS_OPTION_KEYS | {"condition"}
            unknown = [k for k in kw_map if k not in allowed]
            if unknown:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} got unexpected keyword argument(s): {', '.join(unknown)}"
                )
            team_expr = call.args[1] if n_pos >= 2 else kw_map.get("team")
            if team_expr is None and not bound_team:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} missing required argument: 'team'"
                )
            if team_expr is not None and _is_empty_str_literal(team_expr):
                raise ScriptSyntaxError(
                    f"{prefix}{callee} requires a non-empty 'team' argument"
                )
            return
        raise ScriptSyntaxError(f"{prefix}{display_obj} has no method {method!r}")


def _check_user_func_call(
    call: ast.Call, name: str, sig: _StaticFuncSig, kw_map: dict[str, ast.expr]
) -> None:
    prefix = _line_prefix(call)
    n_pos = len(call.args)
    if n_pos > len(sig.params):
        raise ScriptSyntaxError(
            f"{prefix}{name}() takes at most {len(sig.params)} positional argument(s) ({n_pos} given)"
        )
    bound = set(sig.params[:n_pos])
    for k in kw_map:
        if k not in sig.params:
            raise ScriptSyntaxError(
                f"{prefix}{name}() got unexpected keyword argument: {k!r}"
            )
        if k in bound:
            raise ScriptSyntaxError(
                f"{prefix}{name}() got multiple values for argument: {k!r}"
            )
        bound.add(k)
    missing = [p for p in sig.params[: sig.required_count] if p not in bound]
    if missing:
        missing_str = ", ".join(repr(p) for p in missing)
        raise ScriptSyntaxError(
            f"{prefix}{name}() missing required argument(s): {missing_str}"
        )


def _check_builtin_call(
    call: ast.Call, name: str, kw_map: dict[str, ast.expr]
) -> None:
    prefix = _line_prefix(call)
    n_pos = len(call.args)
    if name == "farm_cycle":
        if n_pos > 1:
            raise ScriptSyntaxError(
                f"{prefix}farm_cycle() accepts at most 1 positional condition argument ({n_pos} given)"
            )
        if n_pos == 1 and "until" in kw_map:
            raise ScriptSyntaxError(
                f"{prefix}farm_cycle() received duplicate 'until' argument"
            )
        unknown = [k for k in kw_map if k not in _FARM_CYCLE_OPTION_KEYS]
        if unknown:
            raise ScriptSyntaxError(
                f"{prefix}farm_cycle() got unexpected keyword argument(s): {', '.join(unknown)}"
            )
        return

    if name == "run_script":
        if n_pos > 1:
            raise ScriptSyntaxError(
                f"{prefix}run_script() takes at most 1 positional argument (name)"
            )
        if n_pos == 0 and "name" not in kw_map:
            raise ScriptSyntaxError(
                f"{prefix}run_script() missing required argument: 'name'"
            )
        if n_pos == 1 and "name" in kw_map:
            raise ScriptSyntaxError(
                f"{prefix}run_script() got multiple values for argument: 'name'"
            )
        return

    spec = _BUILTIN_CALL_SPECS.get(name)
    if spec is None:
        return
    min_pos, max_pos, allowed_kwargs, pos_names = spec
    unknown = [k for k in kw_map if k not in allowed_kwargs]
    if unknown:
        raise ScriptSyntaxError(
            f"{prefix}{name}() got unexpected keyword argument(s): {', '.join(unknown)}"
        )
    if max_pos is not None and n_pos > max_pos:
        raise ScriptSyntaxError(
            f"{prefix}{name}() takes at most {max_pos} positional argument(s) ({n_pos} given)"
        )
    bound_pos = set(pos_names[:n_pos])
    for k in kw_map:
        if k in bound_pos:
            raise ScriptSyntaxError(
                f"{prefix}{name}() got multiple values for argument: {k!r}"
            )
    if n_pos < min_pos:
        missing = [p for p in pos_names[n_pos:min_pos] if p not in kw_map]
        if missing:
            missing_str = ", ".join(repr(p) for p in missing)
            raise ScriptSyntaxError(
                f"{prefix}{name}() missing required argument(s): {missing_str}"
            )


def _validate_script_calls(tree: ast.Module) -> None:
    """Statically check function/method call arity, missing required args, and unknown kwargs."""
    # Each scope maps symbol name -> _StaticFuncSig | _StaticPresetBinding | None (shadowed value)
    scopes: list[dict[str, Optional[Any]]] = [
        {
            "explore": _StaticPresetBinding("explore"),
            "realm_raid": _StaticPresetBinding("realm_raid"),
            "soul_zone": _StaticPresetBinding("soul_zone"),
            "awakening_zone": _StaticPresetBinding("awakening_zone"),
            "secret_zone": _StaticPresetBinding("secret_zone"),
            "shikigami_challenge": _StaticPresetBinding("shikigami_challenge"),
            "wanted_quests": _StaticPresetBinding("wanted_quests"),
            "equip_souls": _StaticPresetBinding("equip_souls"),
        }
    ]

    def _lookup(name: str) -> tuple[bool, Optional[Any]]:
        for frame in reversed(scopes):
            if name in frame:
                return True, frame[name]
        return False, None

    def _infer_preset(expr: ast.expr) -> Optional[_StaticPresetBinding]:
        if (
            isinstance(expr, ast.Call)
            and isinstance(expr.func, ast.Attribute)
            and expr.func.attr == "preset"
            and isinstance(expr.func.value, ast.Name)
        ):
            found, binding = _lookup(expr.func.value.id)
            if found and isinstance(binding, _StaticPresetBinding):
                bound_team = binding.bound_team
                if binding.task_type == "equip_souls":
                    team_expr = expr.args[0] if len(expr.args) >= 1 else None
                    if team_expr is None:
                        for kw in expr.keywords:
                            if kw.arg == "team":
                                team_expr = kw.value
                                break
                    if team_expr is not None and not _is_empty_str_literal(team_expr):
                        bound_team = True
                return _StaticPresetBinding(binding.task_type, bound_team=bound_team)
        return None

    def _walk_expr(expr: ast.expr) -> None:
        if isinstance(expr, ast.Call):
            kw_map = _check_keywords_no_star(expr)
            if isinstance(expr.func, ast.Attribute) and isinstance(expr.func.value, ast.Name):
                found, binding = _lookup(expr.func.value.id)
                if found and isinstance(binding, _StaticPresetBinding):
                    _check_task_method_call(
                        expr,
                        expr.func.value.id,
                        binding.task_type,
                        binding.bound_team,
                        expr.func.attr,
                        kw_map,
                    )
            elif isinstance(expr.func, ast.Name):
                fn_name = expr.func.id
                found, binding = _lookup(fn_name)
                if found:
                    if isinstance(binding, _StaticFuncSig):
                        _check_user_func_call(expr, fn_name, binding, kw_map)
                else:
                    _check_builtin_call(expr, fn_name, kw_map)
        for child in ast.iter_child_nodes(expr):
            if isinstance(child, ast.expr):
                _walk_expr(child)

    def _register_target(target: ast.expr, binding: Optional[Any]) -> None:
        if isinstance(target, ast.Name):
            scopes[-1][target.id] = binding
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                _register_target(elt, None)

    def _walk_block(stmts: list[ast.stmt]) -> None:
        # Pre-register FunctionDefs in the current block so forward calls validate too
        for stmt in stmts:
            if isinstance(stmt, ast.FunctionDef):
                params = tuple(a.arg for a in stmt.args.args)
                req_count = len(params) - len(stmt.args.defaults)
                scopes[-1][stmt.name] = _StaticFuncSig(params, req_count)

        for stmt in stmts:
            if isinstance(stmt, ast.FunctionDef):
                for def_expr in stmt.args.defaults:
                    _walk_expr(def_expr)
                fn_frame: dict[str, Optional[Any]] = {a.arg: None for a in stmt.args.args}
                scopes.append(fn_frame)
                try:
                    _walk_block(stmt.body)
                finally:
                    scopes.pop()
            elif isinstance(stmt, ast.Assign):
                _walk_expr(stmt.value)
                preset_binding = _infer_preset(stmt.value)
                for target in stmt.targets:
                    _register_target(target, preset_binding)
            elif isinstance(stmt, ast.AugAssign):
                _walk_expr(stmt.value)
                _register_target(stmt.target, None)
            elif isinstance(stmt, ast.Expr):
                _walk_expr(stmt.value)
            elif isinstance(stmt, ast.Return):
                if stmt.value is not None:
                    _walk_expr(stmt.value)
            elif isinstance(stmt, ast.If):
                _walk_expr(stmt.test)
                _walk_block(stmt.body)
                _walk_block(stmt.orelse)
            elif isinstance(stmt, ast.While):
                _walk_expr(stmt.test)
                _walk_block(stmt.body)
            elif isinstance(stmt, ast.For):
                _walk_expr(stmt.iter)
                _register_target(stmt.target, None)
                _walk_block(stmt.body)
            elif isinstance(stmt, ast.Try):
                _walk_block(stmt.body)
                _walk_block(stmt.finalbody)

    _walk_block(tree.body)


def validate_script(code: str) -> ast.Module:
    """Parse and validate a custom script (high-level declarative or low-level IR)."""
    if not code or not code.strip():
        raise ScriptSyntaxError("Script cannot be empty")
    if is_high_level_dsl(code):
        try:
            code = compile_high_level_dsl(code)
        except HighLevelSyntaxError as exc:
            raise ScriptSyntaxError(str(exc)) from exc
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        line_info = f"Line {exc.lineno} " if exc.lineno else ""
        raise ScriptSyntaxError(f"{line_info}syntax error: {exc.msg}") from exc

    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_AST_NODES):
            lineno = getattr(node, "lineno", None)
            prefix = f"Line {lineno}: " if lineno else ""
            if isinstance(node, (ast.BitAnd, ast.BitOr, ast.Invert)):
                raise ScriptSyntaxError(
                    f"{prefix}Use English logical operators (and / or / not) instead of bitwise operators"
                )
            raise ScriptSyntaxError(
                f"{prefix}Disallowed syntax: {type(node).__name__}"
            )
        if isinstance(node, ast.Try):
            if node.handlers or node.orelse or not node.finalbody:
                raise ScriptSyntaxError(
                    f"Line {node.lineno}: Only 'try: ... finally: ...' blocks are supported"
                )
        if isinstance(node, ast.FunctionDef):
            if node.decorator_list:
                raise ScriptSyntaxError(
                    f"Line {node.lineno}: Function decorators are not allowed"
                )
            if node.name.startswith("_"):
                raise ScriptSyntaxError(
                    f"Line {node.lineno}: Function name cannot start with '_': {node.name}"
                )
            if node.args.vararg or node.args.kwarg or node.args.posonlyargs or node.args.kwonlyargs:
                raise ScriptSyntaxError(
                    f"Line {node.lineno}: Only standard positional/default parameters are supported in def"
                )
        if isinstance(node, ast.arg) and node.arg.startswith("_"):
            raise ScriptSyntaxError(f"Reserved parameter name is forbidden: {node.arg}")
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            raise ScriptSyntaxError(f"Private attribute access is forbidden: {node.attr}")
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            raise ScriptSyntaxError(f"Reserved identifier is forbidden: {node.id}")

    _validate_script_calls(tree)
    return tree


class ScriptInterpreter:
    """Safe tree-walking interpreter for custom English automation scripts."""

    def __init__(
        self,
        *,
        run_exploration: Callable[[ExplorationConfig], ExplorationStats],
        run_realm_raid: Callable[[RealmRaidConfig], RealmRaidStats],
        run_soul_zone: Optional[Callable[[SoulZoneConfig], SoulZoneStats]] = None,
        run_awakening_zone: Optional[Callable[[AwakeningZoneConfig], AwakeningZoneStats]] = None,
        run_secret_zone: Optional[Callable[[SecretZoneConfig], SecretZoneStats]] = None,
        run_shikigami_challenge: Optional[
            Callable[[ShikigamiChallengeConfig], ShikigamiChallengeStats]
        ] = None,
        run_wanted_quests: Optional[Callable[[WantedQuestsConfig], WantedQuestsStats]] = None,
        run_equip_souls: Optional[Callable[[EquipSoulsConfig], EquipSoulsStats]] = None,
        return_courtyard: Optional[Callable[[], None]] = None,
        shutdown_emulator: Optional[Callable[[], Any]] = None,
        set_schedule: Optional[Callable[[str], Any]] = None,
        resource_prober: Optional[Callable[[ScriptState, str, bool], set[str]]] = None,
        script_resolver: Optional[Callable[[str], Optional[str]]] = None,
        sleep_fn: Callable[[float], None] = lambda _: None,
        checkpoint_fn: Callable[[], None] = lambda: None,
        clock_fn: Callable[[], float] = time.monotonic,
        wall_clock_fn: Callable[[], datetime] = datetime.now,
        log_fn: Optional[Callable[[str], None]] = None,
        initial_state: Optional[ScriptState] = None,
        max_steps: int = 50000,
        max_call_depth: int = 32,
    ) -> None:
        self.state = initial_state or ScriptState(_clock=clock_fn, _wall_clock=wall_clock_fn)
        self.state._clock = clock_fn
        self.state._wall_clock = wall_clock_fn
        self._sleep = sleep_fn
        self._checkpoint = checkpoint_fn
        self._clock = clock_fn
        self._max_steps = max_steps
        self._max_call_depth = max_call_depth
        self._steps = 0
        self._script_depth = 0
        self._params_stack: list[dict[str, Any]] = [{}]
        self._script_resolver = script_resolver or _default_script_resolver
        self._resource_prober = resource_prober
        self._probed_groups: set[str] = set()
        self._frame_stack: list[dict[str, Any]] = []
        self._cond_stack: list[dict[str, ast.expr]] = []

        on_finished = self._probed_groups.clear
        self._explore = _ExploreTaskAPI(
            run_exploration, self.state, checkpoint_fn, on_task_finished=on_finished
        )
        self._realm_raid = _RealmRaidTaskAPI(
            run_realm_raid, self.state, checkpoint_fn, on_task_finished=on_finished
        )
        self._soul_zone = _SoulZoneTaskAPI(
            run_soul_zone, self.state, checkpoint_fn, on_task_finished=on_finished
        )
        self._awakening_zone = _AwakeningZoneTaskAPI(
            run_awakening_zone, self.state, checkpoint_fn, on_task_finished=on_finished
        )
        self._secret_zone = _SecretZoneTaskAPI(
            run_secret_zone, self.state, checkpoint_fn, on_task_finished=on_finished
        )
        self._shikigami_challenge = _ShikigamiChallengeTaskAPI(
            run_shikigami_challenge, self.state, checkpoint_fn, on_task_finished=on_finished
        )
        self._wanted_quests = _WantedQuestsTaskAPI(
            run_wanted_quests, self.state, checkpoint_fn, on_task_finished=on_finished
        )
        self._equip_souls = _EquipSoulsTaskAPI(run_equip_souls, self.state, checkpoint_fn)

        def _log_msg(*args: Any) -> None:
            if not args:
                tickets_str = (
                    f"{self.state.tickets}/{self.state.ticket_cap}"
                    if self.state.tickets is not None
                    else "-"
                )
                msg = (
                    f"battles={self.state.total_battles}, "
                    f"wins={self.state.total_wins}, "
                    f"stamina_spent={self.state.stamina_consumed}, "
                    f"tickets={tickets_str}, "
                    f"elapsed={self.state.elapsed_minutes:.1f}m"
                )
            else:
                msg = " ".join(str(a) for a in args)
            logger.info("[script] %s", msg)
            if log_fn is not None:
                log_fn(msg)

        def _wait_seconds(seconds: float = 1.0) -> None:
            sec = max(0.0, float(seconds))
            logger.info("[script] waiting %.1fs", sec)
            self._sleep(sec)

        def _go_courtyard() -> None:
            if return_courtyard is not None:
                return_courtyard()

        def _shutdown_emulator() -> Any:
            logger.info("[script] shutting down emulator")
            if shutdown_emulator is not None:
                return shutdown_emulator()
            return False

        def _set_schedule(profile: str) -> str:
            aliases = {
                "light": "light",
                "medium": "auto",
                "heavy": "event",
                "auto": "auto",
                "event": "event",
                "保守": "light",
                "标准": "auto",
                "高强": "event",
                "轻度": "light",
                "中度": "auto",
                "重度": "event",
                "自动": "auto",
                "活动": "event",
            }
            raw_key = str(profile).strip().lower()
            normalized = aliases.get(raw_key)
            if normalized is None:
                raise ScriptRuntimeError(
                    f"Invalid schedule profile {profile!r}; expected light/medium/heavy (or 保守/标准/高强)"
                )
            self.state.schedule_profile = normalized
            logger.info("[script] schedule profile -> %s", normalized)
            if set_schedule is not None:
                set_schedule(normalized)
            return normalized

        def _parse_clock_minutes(spec: Any) -> int:
            raw = str(spec).strip()
            m = re.fullmatch(r"(\d{1,2}):(\d{2})", raw)
            if not m:
                raise ScriptRuntimeError(
                    f"Invalid clock time {spec!r}; expected 24-hour 'HH:MM'"
                )
            hour, minute = int(m.group(1)), int(m.group(2))
            if not (0 <= hour <= 23 and 0 <= minute <= 59):
                raise ScriptRuntimeError(
                    f"Invalid clock time {spec!r}; expected 00:00 ~ 23:59"
                )
            return hour * 60 + minute

        def _cur_clock_minutes() -> int:
            now_dt = self.state._wall_clock()
            return int(now_dt.hour) * 60 + int(now_dt.minute)

        def _clock_after(time_str: str) -> bool:
            return _cur_clock_minutes() >= _parse_clock_minutes(time_str)

        def _clock_before(time_str: str) -> bool:
            return _cur_clock_minutes() < _parse_clock_minutes(time_str)

        def _clock_between(start_str: str, end_str: str) -> bool:
            start_m = _parse_clock_minutes(start_str)
            end_m = _parse_clock_minutes(end_str)
            cur_m = _cur_clock_minutes()
            if start_m == end_m:
                return True
            if start_m < end_m:
                return start_m <= cur_m < end_m
            return cur_m >= start_m or cur_m < end_m

        def _stop_script(reason: str = "") -> None:
            raise _StopSignal(str(reason))

        def _get_param(name: str, default: Any = None) -> Any:
            key = str(name).strip()
            if not key:
                raise ScriptRuntimeError("param() requires a non-empty parameter name")
            cur_params = self._params_stack[-1] if self._params_stack else {}
            if key in cur_params and cur_params[key] is not None:
                return cur_params[key]
            if key in cur_params:
                return cur_params[key]
            return default

        def _run_named_script(name: str, **script_params: Any) -> ScriptState:
            script_name = str(name).strip()
            if not script_name:
                raise ScriptRuntimeError("run_script() requires a non-empty script name")
            if self._script_depth >= self._max_call_depth:
                raise ScriptRuntimeError(
                    f"Maximum script call depth ({self._max_call_depth}) exceeded"
                )
            code = self._script_resolver(script_name)
            if code is None:
                raise ScriptRuntimeError(f"Script not found: {script_name!r}")
            sub_tree = validate_script(code)
            self._script_depth += 1
            saved_frames = self._frame_stack
            saved_cond_stack = self._cond_stack
            saved_cond_defs = self._condition_defs
            saved_env = dict(self.env)
            self._params_stack.append(dict(script_params))
            self._frame_stack = []
            self._cond_stack = []
            self._condition_defs = {}
            self.env["params"] = dict(script_params)
            try:
                self._exec_block(sub_tree.body)
            except _ReturnSignal as exc:
                raise ScriptRuntimeError("'return' outside function") from exc
            finally:
                self._params_stack.pop()
                self._frame_stack = saved_frames
                self._cond_stack = saved_cond_stack
                self._condition_defs = saved_cond_defs
                self.env.clear()
                self.env.update(saved_env)
                self._script_depth -= 1
            return self.state

        self._live_getters: dict[str, Callable[[], Any]] = {
            "schedule_profile": lambda: self.state.schedule_profile,
            "tickets": lambda: self.state.tickets,
            "ticket_cap": lambda: self.state.ticket_cap,
            "tickets_full": lambda: self.state.tickets_full,
            "tickets_empty": lambda: self.state.tickets_empty,
            "has_tickets": lambda: self.state.has_tickets,
            "challenge_tickets": lambda: self.state.challenge_tickets,
            "orochi_scales": lambda: self.state.orochi_scales,
            "orochi_scales_cap": lambda: self.state.orochi_scales_cap,
            "golden_scales": lambda: self.state.golden_scales,
            "awakening_high": lambda: self.state.awakening_high,
            "awakening_mid": lambda: self.state.awakening_mid,
            "awakening_low": lambda: self.state.awakening_low,
            "fire_high": lambda: self.state.fire_high,
            "fire_mid": lambda: self.state.fire_mid,
            "fire_low": lambda: self.state.fire_low,
            "wind_high": lambda: self.state.wind_high,
            "wind_mid": lambda: self.state.wind_mid,
            "wind_low": lambda: self.state.wind_low,
            "water_high": lambda: self.state.water_high,
            "water_mid": lambda: self.state.water_mid,
            "water_low": lambda: self.state.water_low,
            "thunder_high": lambda: self.state.thunder_high,
            "thunder_mid": lambda: self.state.thunder_mid,
            "thunder_low": lambda: self.state.thunder_low,
            "stamina": lambda: self.state.stamina,
            "stamina_spent": lambda: self.state.stamina_consumed,
            "has_stamina": lambda: self.state.has_stamina,
            "battles": lambda: self.state.total_battles,
            "wins": lambda: self.state.total_wins,
            "losses": lambda: self.state.total_losses,
            "win_rate": lambda: self.state.win_rate,
            "elapsed_seconds": lambda: self.state.elapsed_seconds,
            "elapsed_minutes": lambda: self.state.elapsed_minutes,
            "elapsed_hours": lambda: self.state.elapsed_hours,
            "wall_elapsed_seconds": lambda: self.state.wall_elapsed_seconds,
            "wall_elapsed_minutes": lambda: self.state.wall_elapsed_minutes,
            "wall_elapsed_hours": lambda: self.state.wall_elapsed_hours,
            "excluded_seconds": lambda: self.state.excluded_seconds,
            "clock": lambda: self.state.clock,
            "clock_hour": lambda: self.state.clock_hour,
            "clock_minute": lambda: self.state.clock_minute,
            "stamina_per_hour": lambda: self.state.stamina_per_hour,
            "current_team": lambda: self.state.current_team,
            "current_group": lambda: self.state.current_group,
            "last_stop_reason": lambda: self.state.last_stop_reason,
        }
        self._live_bool_names: frozenset[str] = frozenset(
            {"tickets_full", "tickets_empty", "has_tickets", "has_stamina"}
        )
        # Named live condition expressions, e.g. `A = tickets_full or stamina_spent >= 300`
        # so `explore.run_until(A)` and `while A:` re-evaluate `A` dynamically.
        self._condition_defs: dict[str, ast.expr] = {}

        self.env: dict[str, Any] = {
            # Core task objects
            "explore": self._explore,
            "realm_raid": self._realm_raid,
            "soul_zone": self._soul_zone,
            "awakening_zone": self._awakening_zone,
            "secret_zone": self._secret_zone,
            "shikigami_challenge": self._shikigami_challenge,
            "wanted_quests": self._wanted_quests,
            "equip_souls": self._equip_souls,
            "state": self.state,
            # High-level workflow & helper actions
            "farm_cycle": self._farm_cycle,
            "param": _get_param,
            "params": {},
            "run_script": _run_named_script,
            "return_courtyard": _go_courtyard,
            "shutdown_emulator": _shutdown_emulator,
            "set_schedule": _set_schedule,
            "schedule": _set_schedule,
            "after": _clock_after,
            "before": _clock_before,
            "between": _clock_between,
            "refresh": self._refresh_resource,
            "wait": _wait_seconds,
            "log": _log_msg,
            "stop": _stop_script,
            # Standard safe builtins
            "range": range,
            "len": len,
            "min": min,
            "max": max,
            "abs": abs,
            "round": round,
            "sum": sum,
            "any": any,
            "all": all,
            "enumerate": enumerate,
            "zip": zip,
            "sorted": sorted,
            "int": int,
            "float": float,
            "str": str,
            "bool": bool,
            "True": True,
            "False": False,
            "None": None,
        }

    def _farm_cycle(
        self,
        until: Optional[Callable[[], bool]] = None,
        *,
        max_cycles: int = 0,
        target_stamina: Optional[int] = None,
        max_minutes: Optional[float] = None,
        explore_team: Optional[str] = None,
        explore_group: str = "",
        raid_team: Optional[str] = None,
        raid_group: str = "",
        difficulty: str = "hard",
        buffs: Any = None,
        buff_mode: str = "any",
        chapters: int = 1,
        max_attempts: int = 2,
        refresh_on_fail: bool = True,
        auto_refresh: bool = True,
        min_tickets: int = 1,
        leave_tickets: int = 0,
        max_iterations: int = 200,
    ) -> TaskRunResult:
        """High-level Explore <-> Realm Raid cycle with optional automatic soul-team switching."""
        total = TaskRunResult(ran=False)
        cycles_done = 0
        leave = max(0, int(leave_tickets))
        cap_cycles = max(0, int(max_cycles))

        def _stop_reason() -> Optional[str]:
            if until is not None and bool(until()):
                return "condition_met"
            if (
                target_stamina is not None
                and self.state.stamina_consumed >= int(target_stamina)
            ):
                return "target_stamina_reached"
            if (
                max_minutes is not None
                and self.state.elapsed_minutes >= float(max_minutes)
            ):
                return "time_limit_reached"
            if cap_cycles > 0 and cycles_done >= cap_cycles:
                return "max_cycles_reached"
            return None

        def _can_raid() -> bool:
            if not self.state.has_tickets:
                return False
            if self.state.tickets is not None and self.state.tickets <= leave:
                return False
            return True

        for _ in range(max(1, int(max_iterations))):
            self._tick()
            reason = _stop_reason()
            if reason is not None:
                total.stop_reason = reason
                break

            can_explore = self.state.has_stamina and (not self.state.tickets_full)
            can_raid = _can_raid()
            if not can_explore and not can_raid:
                total.stop_reason = "resources_exhausted"
                break

            progress = False

            if can_explore:
                if explore_team:
                    self._equip_souls.ensure(explore_team, group=explore_group)
                exp_step = self._explore.run_until(
                    lambda: (
                        self.state.tickets_full
                        or (not self.state.has_stamina)
                        or (_stop_reason() is not None)
                    ),
                    difficulty=difficulty,
                    chapters=chapters,
                    buffs=buffs,
                    buff_mode=buff_mode,
                )
                if exp_step.ran:
                    total.ran = True
                    total.chapters += exp_step.chapters
                    total.battles += exp_step.battles
                    total.stamina += exp_step.stamina
                    total.tickets = exp_step.tickets
                    total.ticket_cap = exp_step.ticket_cap
                    total.stop_reason = exp_step.stop_reason
                    if exp_step.battles > 0 or exp_step.chapters > 0:
                        progress = True

            reason = _stop_reason()
            if reason is not None:
                total.stop_reason = reason
                cycles_done += 1
                break

            if _can_raid():
                if raid_team:
                    self._equip_souls.ensure(raid_team, group=raid_group)
                effective_min_tickets = (
                    max(int(min_tickets), leave + 1) if leave > 0 else int(min_tickets)
                )
                raid_step = self._realm_raid.run_until(
                    lambda: (
                        self.state.tickets_empty
                        or (self.state.tickets is not None and self.state.tickets <= leave)
                        or (_stop_reason() is not None)
                    ),
                    max_attempts=max_attempts,
                    refresh_on_fail=refresh_on_fail,
                    auto_refresh=auto_refresh,
                    min_tickets=effective_min_tickets,
                )
                if raid_step.ran:
                    total.ran = True
                    total.battles += raid_step.battles
                    total.wins += raid_step.wins
                    total.losses += raid_step.losses
                    total.refreshes += raid_step.refreshes
                    total.tickets = raid_step.tickets
                    total.ticket_cap = raid_step.ticket_cap
                    total.stop_reason = raid_step.stop_reason
                    if raid_step.battles > 0:
                        progress = True

            cycles_done += 1
            total.cycles = cycles_done
            if not progress:
                break

        total.cycles = cycles_done
        return total

    def _current_env(self) -> dict[str, Any]:
        return self._frame_stack[-1] if self._frame_stack else self.env

    def _current_cond_defs(self) -> dict[str, ast.expr]:
        return self._cond_stack[-1] if self._cond_stack else self._condition_defs

    def _is_condition_expr(self, expr: ast.expr, target_name: str) -> bool:
        """Return True if `expr` is a named boolean condition suitable for live re-evaluation."""
        for node in ast.walk(expr):
            if isinstance(node, ast.Name) and node.id == target_name:
                return False
        if isinstance(expr, (ast.BoolOp, ast.Compare)):
            return True
        if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
            return True
        if (
            isinstance(expr, ast.Call)
            and isinstance(expr.func, ast.Name)
            and expr.func.id in {"after", "before", "between"}
        ):
            return True
        if isinstance(expr, ast.Name) and (
            expr.id in self._live_bool_names
            or expr.id in self._current_cond_defs()
            or expr.id in self._condition_defs
        ):
            return True
        return False

    def _assign_target(
        self,
        target: ast.expr,
        value: Any,
        *,
        value_ast: Optional[ast.expr] = None,
    ) -> None:
        env = self._current_env()
        cond_defs = self._current_cond_defs()
        if isinstance(target, ast.Name):
            if not self._frame_stack and target.id in self._live_getters:
                raise ScriptRuntimeError(
                    f"Cannot overwrite built-in live state variable: {target.id}"
                )
            env[target.id] = value
            if value_ast is not None and self._is_condition_expr(value_ast, target.id):
                cond_defs[target.id] = value_ast
            else:
                cond_defs.pop(target.id, None)
            return
        if isinstance(target, (ast.Tuple, ast.List)):
            try:
                seq = list(value)
            except TypeError as exc:
                raise ScriptRuntimeError(
                    f"Cannot unpack non-iterable {type(value).__name__}"
                ) from exc
            if len(seq) != len(target.elts):
                raise ScriptRuntimeError(
                    f"Unpacking mismatch: expected {len(target.elts)} values, got {len(seq)}"
                )
            for sub_target, sub_val in zip(target.elts, seq):
                self._assign_target(sub_target, sub_val)
            return
        raise ScriptRuntimeError("Assignment target must be a variable name or tuple")

    def _is_resource_missing(self, name: str) -> bool:
        if name in ("stamina", "has_stamina"):
            return self.state.stamina is None
        if name in ("tickets", "ticket_cap", "tickets_full", "tickets_empty", "has_tickets"):
            return self.state.tickets is None
        if name == "challenge_tickets":
            return self.state.challenge_tickets is None
        if name in ("orochi_scales", "orochi_scales_cap"):
            return self.state.orochi_scales is None
        if name == "golden_scales":
            return self.state.golden_scales is None
        if name in (
            "awakening_high", "awakening_mid", "awakening_low",
            "fire_high", "fire_mid", "fire_low",
            "wind_high", "wind_mid", "wind_low",
            "water_high", "water_mid", "water_low",
            "thunder_high", "thunder_mid", "thunder_low",
        ):
            return getattr(self.state, name, None) is None
        return False

    def _ensure_resource(self, name: str) -> None:
        if self._resource_prober is None:
            return
        group = resolve_probe_group(name)
        if group is None or group in self._probed_groups:
            return
        if not self._is_resource_missing(name):
            return
        self._probed_groups.add(group)
        updated = self._resource_prober(self.state, group, False)
        if updated:
            self._probed_groups.update(updated)

    def _refresh_resource(self, target: str = "all") -> set[str]:
        self._checkpoint()
        if self._resource_prober is None:
            logger.warning(
                "[script] refresh(%r) skipped: resource prober not configured",
                target,
            )
            return set()
        key = str(target or "all").strip().lower()
        if key in ("", "all"):
            groups: tuple[str, ...] = ("challenge_tickets", "soul_orochi", "awakening:current")
        else:
            grp = resolve_probe_group(key)
            if grp is None:
                raise ScriptRuntimeError(
                    f"Unknown refresh target: {target!r} "
                    "(valid: 'all', 'stamina', 'tickets', 'challenge_tickets', "
                    "'soul'/'orochi', 'golden_scales', 'awakening', "
                    "'fire', 'wind', 'water', 'thunder')"
                )
            groups = (grp,)
        refreshed: set[str] = set()
        for grp in groups:
            self._probed_groups.add(grp)
            updated = self._resource_prober(self.state, grp, True)
            if updated:
                refreshed.update(updated)
                self._probed_groups.update(updated)
        return refreshed

    def execute(
        self,
        code: str,
        *,
        params: Optional[dict[str, Any]] = None,
    ) -> ScriptState:
        tree = validate_script(code)
        self._steps = 0
        self._script_depth = 0
        self._probed_groups.clear()
        self._condition_defs.clear()
        self._frame_stack.clear()
        self._cond_stack.clear()
        bound_params = dict(params) if params is not None else {}
        self._params_stack = [bound_params]
        self.env["params"] = dict(bound_params)
        if self.state.started_at is None:
            self.state.started_at = self._clock()
        try:
            self._exec_block(tree.body)
        except _StopSignal as sig:
            reason = sig.reason.strip() or "script_stopped"
            self.state.last_stop_reason = reason
            logger.info("[script] stopped early: %s", reason)
        except _ReturnSignal as exc:
            raise ScriptRuntimeError("'return' outside function") from exc
        return self.state

    def _tick(self) -> None:
        self._checkpoint()
        self._steps += 1
        if self._steps > self._max_steps:
            raise ScriptRuntimeError(
                f"Script exceeded step limit ({self._max_steps}); check for an infinite loop"
            )

    def _exec_block(self, stmts: list[ast.stmt]) -> None:
        for stmt in stmts:
            self._tick()
            self._exec_stmt(stmt)

    def _exec_stmt(self, stmt: ast.stmt) -> None:
        if isinstance(stmt, ast.Pass):
            return
        if isinstance(stmt, ast.Expr):
            self._eval_expr(stmt.value)
            return
        if isinstance(stmt, ast.FunctionDef):
            params = [a.arg for a in stmt.args.args]
            defaults: dict[str, Any] = {}
            if stmt.args.defaults:
                offset = len(params) - len(stmt.args.defaults)
                for p_name, def_expr in zip(params[offset:], stmt.args.defaults):
                    defaults[p_name] = self._eval_expr(def_expr)
            fn = _UserFunction(stmt.name, params, defaults, stmt.body, self)
            env = self._current_env()
            if not self._frame_stack and stmt.name in self._live_getters:
                raise ScriptRuntimeError(
                    f"Cannot overwrite built-in live state variable: {stmt.name}"
                )
            env[stmt.name] = fn
            self._current_cond_defs().pop(stmt.name, None)
            return
        if isinstance(stmt, ast.Return):
            if not self._frame_stack:
                raise ScriptRuntimeError("'return' outside function")
            val = self._eval_expr(stmt.value) if stmt.value is not None else None
            raise _ReturnSignal(val)
        if isinstance(stmt, ast.Assign):
            val = self._eval_expr(stmt.value, expand_conditions=True)
            for target in stmt.targets:
                self._assign_target(target, val, value_ast=stmt.value)
            return
        if isinstance(stmt, ast.AugAssign):
            if not isinstance(stmt.target, ast.Name):
                raise ScriptRuntimeError("Augmented assignment target must be a variable name")
            if not self._frame_stack and stmt.target.id in self._live_getters:
                raise ScriptRuntimeError(
                    f"Cannot modify built-in live state variable: {stmt.target.id}"
                )
            cur = self._eval_expr(ast.Name(id=stmt.target.id, ctx=ast.Load()))
            rhs = self._eval_expr(stmt.value)
            self._current_env()[stmt.target.id] = self._apply_binop(stmt.op, cur, rhs)
            self._current_cond_defs().pop(stmt.target.id, None)
            return
        if isinstance(stmt, ast.If):
            if bool(self._eval_expr(stmt.test, expand_conditions=True)):
                self._exec_block(stmt.body)
            elif stmt.orelse:
                self._exec_block(stmt.orelse)
            return
        if isinstance(stmt, ast.While):
            while bool(self._eval_expr(stmt.test, expand_conditions=True)):
                self._tick()
                try:
                    self._exec_block(stmt.body)
                except _ContinueSignal:
                    continue
                except _BreakSignal:
                    break
            return
        if isinstance(stmt, ast.For):
            iterable = self._eval_expr(stmt.iter)
            for item in iterable:
                self._tick()
                self._assign_target(stmt.target, item)
                try:
                    self._exec_block(stmt.body)
                except _ContinueSignal:
                    continue
                except _BreakSignal:
                    break
            return
        if isinstance(stmt, ast.Break):
            raise _BreakSignal()
        if isinstance(stmt, ast.Continue):
            raise _ContinueSignal()
        if isinstance(stmt, ast.Try):
            stop_sig: Optional[_StopSignal] = None
            try:
                self._exec_block(stmt.body)
            except _StopSignal as sig:
                stop_sig = sig
                reason = sig.reason.strip() or "script_stopped"
                self.state.last_stop_reason = reason
            if stmt.finalbody:
                self._exec_block(stmt.finalbody)
            if stop_sig is not None:
                raise stop_sig
            return
        raise ScriptRuntimeError(f"Unsupported statement: {type(stmt).__name__}")

    def _eval_expr(
        self,
        expr: ast.expr,
        *,
        expand_conditions: bool = False,
        _seen: frozenset[str] = frozenset(),
    ) -> Any:
        if isinstance(expr, ast.Constant):
            return expr.value
        if isinstance(expr, ast.JoinedStr):
            return "".join(
                str(self._eval_expr(v, expand_conditions=expand_conditions, _seen=_seen))
                for v in expr.values
            )
        if isinstance(expr, ast.FormattedValue):
            val = self._eval_expr(
                expr.value, expand_conditions=expand_conditions, _seen=_seen
            )
            if expr.conversion == 115:  # !s
                val = str(val)
            elif expr.conversion == 114:  # !r
                val = repr(val)
            elif expr.conversion == 97:  # !a
                val = ascii(val)
            spec = (
                str(
                    self._eval_expr(
                        expr.format_spec,
                        expand_conditions=expand_conditions,
                        _seen=_seen,
                    )
                )
                if expr.format_spec is not None
                else ""
            )
            try:
                return format(val, spec)
            except (ValueError, TypeError) as exc:
                raise ScriptRuntimeError(
                    f"Invalid format specifier {spec!r}: {exc}"
                ) from exc
        if isinstance(expr, ast.Name):
            # 1. Local function frame (allows function args/locals cleanly)
            if self._frame_stack:
                local_conds = self._cond_stack[-1]
                local_env = self._frame_stack[-1]
                if (
                    expand_conditions
                    and expr.id in local_conds
                    and expr.id not in _seen
                ):
                    return self._eval_expr(
                        local_conds[expr.id],
                        expand_conditions=True,
                        _seen=_seen | {expr.id},
                    )
                if expr.id in local_env:
                    return local_env[expr.id]
            # 2. Built-in live state getters (auto-probe on demand when unknown)
            if expr.id in self._live_getters:
                self._ensure_resource(expr.id)
                return self._live_getters[expr.id]()
            # 3. Global live condition definitions
            if (
                expand_conditions
                and expr.id in self._condition_defs
                and expr.id not in _seen
            ):
                return self._eval_expr(
                    self._condition_defs[expr.id],
                    expand_conditions=True,
                    _seen=_seen | {expr.id},
                )
            # 4. Global script environment
            if expr.id in self.env:
                return self.env[expr.id]
            raise ScriptRuntimeError(f"Undefined variable: {expr.id}")
        if isinstance(expr, ast.List):
            return [
                self._eval_expr(e, expand_conditions=expand_conditions, _seen=_seen)
                for e in expr.elts
            ]
        if isinstance(expr, ast.Tuple):
            return tuple(
                self._eval_expr(e, expand_conditions=expand_conditions, _seen=_seen)
                for e in expr.elts
            )
        if isinstance(expr, ast.Set):
            return {
                self._eval_expr(e, expand_conditions=expand_conditions, _seen=_seen)
                for e in expr.elts
            }
        if isinstance(expr, ast.Dict):
            return {
                self._eval_expr(k, expand_conditions=expand_conditions, _seen=_seen):
                self._eval_expr(v, expand_conditions=expand_conditions, _seen=_seen)
                for k, v in zip(expr.keys, expr.values)
                if k is not None
            }
        if isinstance(expr, (ast.ListComp, ast.SetComp, ast.DictComp)):
            return self._eval_comprehension(
                expr, expand_conditions=expand_conditions, _seen=_seen
            )
        if isinstance(expr, ast.UnaryOp):
            val = self._eval_expr(
                expr.operand, expand_conditions=expand_conditions, _seen=_seen
            )
            if isinstance(expr.op, ast.Not):
                return not bool(val)
            if isinstance(expr.op, ast.UAdd):
                return +val
            if isinstance(expr.op, ast.USub):
                return -val
        if isinstance(expr, ast.BinOp):
            left = self._eval_expr(
                expr.left, expand_conditions=expand_conditions, _seen=_seen
            )
            right = self._eval_expr(
                expr.right, expand_conditions=expand_conditions, _seen=_seen
            )
            return self._apply_binop(expr.op, left, right)
        if isinstance(expr, ast.BoolOp):
            if isinstance(expr.op, ast.And):
                result: Any = True
                for v in expr.values:
                    result = self._eval_expr(
                        v, expand_conditions=expand_conditions, _seen=_seen
                    )
                    if not bool(result):
                        return result
                return result
            if isinstance(expr.op, ast.Or):
                result = False
                for v in expr.values:
                    result = self._eval_expr(
                        v, expand_conditions=expand_conditions, _seen=_seen
                    )
                    if bool(result):
                        return result
                return result
        if isinstance(expr, ast.Compare):
            left = self._eval_expr(
                expr.left, expand_conditions=expand_conditions, _seen=_seen
            )
            for op, comp in zip(expr.ops, expr.comparators):
                right = self._eval_expr(
                    comp, expand_conditions=expand_conditions, _seen=_seen
                )
                if not self._apply_compare(op, left, right):
                    return False
                left = right
            return True
        if isinstance(expr, ast.IfExp):
            return (
                self._eval_expr(expr.body, expand_conditions=expand_conditions, _seen=_seen)
                if bool(self._eval_expr(expr.test, expand_conditions=True, _seen=_seen))
                else self._eval_expr(expr.orelse, expand_conditions=expand_conditions, _seen=_seen)
            )
        if isinstance(expr, ast.Attribute):
            obj = self._eval_expr(expr.value)
            if expr.attr.startswith("_"):
                raise ScriptRuntimeError(f"Private attribute access is forbidden: {expr.attr}")
            if not hasattr(obj, expr.attr):
                raise ScriptRuntimeError(f"Object has no attribute {expr.attr!r}")
            if obj is self.state:
                self._ensure_resource(expr.attr)
            return getattr(obj, expr.attr)
        if isinstance(expr, ast.Slice):
            lower = self._eval_expr(expr.lower) if expr.lower is not None else None
            upper = self._eval_expr(expr.upper) if expr.upper is not None else None
            step = self._eval_expr(expr.step) if expr.step is not None else None
            return slice(lower, upper, step)
        if isinstance(expr, ast.Subscript):
            obj = self._eval_expr(expr.value)
            idx = self._eval_expr(expr.slice)
            return obj[idx]
        if isinstance(expr, ast.Call):
            return self._eval_call(expr)
        raise ScriptRuntimeError(f"Unsupported expression: {type(expr).__name__}")

    def _eval_call(self, call: ast.Call) -> Any:
        # 1. Lazy condition evaluation for `task.run_when(cond, ...)`, `task.run_until(cond, ...)`, `task.run_while(cond, ...)`
        if isinstance(call.func, ast.Attribute) and call.func.attr in (
            "run_when",
            "run_until",
            "run_while",
        ):
            target_obj = self._eval_expr(call.func.value)
            if isinstance(
                target_obj,
                (_ExploreTaskAPI, _RealmRaidTaskAPI, _SoulZoneTaskAPI, _AwakeningZoneTaskAPI),
            ):
                if len(call.args) > 1:
                    raise ScriptRuntimeError(
                        f"{call.func.attr}() accepts at most 1 positional condition expression"
                    )
                cond_ast: Optional[ast.expr] = call.args[0] if call.args else None
                kwargs: dict[str, Any] = {}
                for kw in call.keywords:
                    if kw.arg is None:
                        continue
                    if kw.arg == "condition":
                        if cond_ast is not None:
                            raise ScriptRuntimeError(
                                f"{call.func.attr}() received duplicate 'condition' argument"
                            )
                        cond_ast = kw.value
                    else:
                        kwargs[kw.arg] = self._eval_expr(kw.value)

                cond_fn = (
                    (lambda expr=cond_ast: bool(self._eval_expr(expr, expand_conditions=True)))
                    if cond_ast is not None
                    else None
                )
                method = getattr(target_obj, call.func.attr)
                try:
                    return method(cond_fn, **kwargs)
                except TypeError as exc:
                    raise ScriptRuntimeError(str(exc)) from exc

            if isinstance(target_obj, _EquipSoulsTaskAPI) and call.func.attr == "run_when":
                if len(call.args) > 2:
                    raise ScriptRuntimeError(
                        "equip_souls.run_when() accepts at most 2 positional arguments (condition, team)"
                    )
                cond_ast = call.args[0] if len(call.args) >= 1 else None
                team_val = self._eval_expr(call.args[1]) if len(call.args) >= 2 else None
                kwargs = {}
                for kw in call.keywords:
                    if kw.arg is None:
                        continue
                    if kw.arg == "condition":
                        if cond_ast is not None:
                            raise ScriptRuntimeError(
                                "equip_souls.run_when() received duplicate 'condition' argument"
                            )
                        cond_ast = kw.value
                    else:
                        kwargs[kw.arg] = self._eval_expr(kw.value)
                cond_fn = (
                    (lambda expr=cond_ast: bool(self._eval_expr(expr, expand_conditions=True)))
                    if cond_ast is not None
                    else None
                )
                try:
                    return target_obj.run_when(cond_fn, team=team_val, **kwargs)
                except TypeError as exc:
                    raise ScriptRuntimeError(str(exc)) from exc

        # 2. Lazy `until` condition evaluation for `farm_cycle(until, ...)`
        if isinstance(call.func, ast.Name) and call.func.id == "farm_cycle":
            if len(call.args) > 1:
                raise ScriptRuntimeError(
                    "farm_cycle() accepts at most 1 positional condition expression (until)"
                )
            until_ast: Optional[ast.expr] = call.args[0] if call.args else None
            kwargs = {}
            for kw in call.keywords:
                if kw.arg is None:
                    continue
                if kw.arg == "until":
                    if until_ast is not None:
                        raise ScriptRuntimeError(
                            "farm_cycle() received duplicate 'until' argument"
                        )
                    until_ast = kw.value
                else:
                    kwargs[kw.arg] = self._eval_expr(kw.value)
            until_fn = (
                (lambda expr=until_ast: bool(self._eval_expr(expr, expand_conditions=True)))
                if until_ast is not None
                else None
            )
            try:
                return self._farm_cycle(until_fn, **kwargs)
            except TypeError as exc:
                raise ScriptRuntimeError(str(exc)) from exc

        fn = self._eval_expr(call.func)
        if not callable(fn):
            raise ScriptRuntimeError(f"Target is not callable: {fn!r}")
        args = [self._eval_expr(a) for a in call.args]
        kwargs = {
            kw.arg: self._eval_expr(kw.value)
            for kw in call.keywords
            if kw.arg is not None
        }
        try:
            return fn(*args, **kwargs)
        except TypeError as exc:
            raise ScriptRuntimeError(str(exc)) from exc

    @staticmethod
    def _apply_binop(op: ast.operator, left: Any, right: Any) -> Any:
        if isinstance(op, ast.Add):
            return left + right
        if isinstance(op, ast.Sub):
            return left - right
        if isinstance(op, ast.Mult):
            return left * right
        if isinstance(op, ast.Div):
            return left / right
        if isinstance(op, ast.FloorDiv):
            return left // right
        if isinstance(op, ast.Mod):
            return left % right
        raise ScriptRuntimeError(f"Unsupported operator: {type(op).__name__}")

    def _eval_comprehension(
        self,
        expr: ast.ListComp | ast.SetComp | ast.DictComp,
        *,
        expand_conditions: bool,
        _seen: frozenset[str],
    ) -> Any:
        comp_env: dict[str, Any] = {}
        self._frame_stack.append(comp_env)
        self._cond_stack.append({})
        try:
            if isinstance(expr, ast.ListComp):
                result_list: list[Any] = []
                self._run_comp_generators(
                    expr.generators,
                    0,
                    lambda: result_list.append(
                        self._eval_expr(
                            expr.elt,
                            expand_conditions=expand_conditions,
                            _seen=_seen,
                        )
                    ),
                )
                return result_list
            if isinstance(expr, ast.SetComp):
                result_set: set[Any] = set()
                self._run_comp_generators(
                    expr.generators,
                    0,
                    lambda: result_set.add(
                        self._eval_expr(
                            expr.elt,
                            expand_conditions=expand_conditions,
                            _seen=_seen,
                        )
                    ),
                )
                return result_set
            result_dict: dict[Any, Any] = {}
            self._run_comp_generators(
                expr.generators,
                0,
                lambda: result_dict.__setitem__(
                    self._eval_expr(
                        expr.key,
                        expand_conditions=expand_conditions,
                        _seen=_seen,
                    ),
                    self._eval_expr(
                        expr.value,
                        expand_conditions=expand_conditions,
                        _seen=_seen,
                    ),
                ),
            )
            return result_dict
        finally:
            self._frame_stack.pop()
            self._cond_stack.pop()

    def _run_comp_generators(
        self,
        generators: list[ast.comprehension],
        idx: int,
        emit_fn: Callable[[], None],
    ) -> None:
        if idx >= len(generators):
            emit_fn()
            return
        gen = generators[idx]
        iterable = self._eval_expr(gen.iter)
        for item in iterable:
            self._tick()
            self._assign_target(gen.target, item)
            if all(bool(self._eval_expr(cond, expand_conditions=True)) for cond in gen.ifs):
                self._run_comp_generators(generators, idx + 1, emit_fn)

    @staticmethod
    def _apply_compare(op: ast.cmpop, left: Any, right: Any) -> bool:
        if isinstance(op, ast.Eq):
            return bool(left == right)
        if isinstance(op, ast.NotEq):
            return bool(left != right)
        if isinstance(op, ast.Is):
            return left is right
        if isinstance(op, ast.IsNot):
            return left is not right
        if isinstance(op, ast.In):
            return bool(left in right)
        if isinstance(op, ast.NotIn):
            return bool(left not in right)
        # Unknown live metrics (None) evaluate ordering comparisons safely to False
        if left is None or right is None:
            return False
        if isinstance(op, ast.Lt):
            return bool(left < right)
        if isinstance(op, ast.LtE):
            return bool(left <= right)
        if isinstance(op, ast.Gt):
            return bool(left > right)
        if isinstance(op, ast.GtE):
            return bool(left >= right)
        raise ScriptRuntimeError(f"Unsupported comparison: {type(op).__name__}")


@dataclass
class CustomScript:
    """Persisted or built-in automation script."""

    name: str
    code: str
    source_path: Optional[Path] = None
    is_builtin: bool = False


def list_builtin_scripts(
    builtin_dir: Path = DEFAULT_BUILTIN_SCRIPTS_DIR,
) -> list[CustomScript]:
    """Load all built-in DSL source files from `src/onmyoji/builtin_scripts/`."""
    if not builtin_dir.exists():
        return []
    scripts: list[CustomScript] = []
    for fp in sorted(builtin_dir.rglob("*")):
        if not fp.is_file() or fp.suffix.lower() not in SCRIPT_FILE_SUFFIXES:
            continue
        code = fp.read_text(encoding="utf-8")
        if not code.strip():
            continue
        name = fp.relative_to(builtin_dir).with_suffix("").as_posix().strip()
        if not name:
            continue
        scripts.append(
            CustomScript(name=name, code=code, source_path=fp, is_builtin=True)
        )
    return scripts


def load_builtin_script(
    name: str,
    builtin_dir: Path = DEFAULT_BUILTIN_SCRIPTS_DIR,
) -> CustomScript:
    """Load a specific built-in DSL script by name (e.g. 'explore', 'realm_raid')."""
    clean = name.strip()
    for suffix in SCRIPT_FILE_SUFFIXES:
        candidate = builtin_dir / f"{clean}{suffix}"
        if candidate.is_file():
            return CustomScript(
                name=clean,
                code=candidate.read_text(encoding="utf-8"),
                source_path=candidate,
                is_builtin=True,
            )
    raise FileNotFoundError(
        f"Built-in DSL script {clean!r} not found in {builtin_dir}"
    )


def _default_script_resolver(name: str) -> Optional[str]:
    """Resolve a script name from user `configs/scripts/` first, then built-in DSL dir."""
    clean = name.strip()
    if not clean:
        return None
    for base_dir in (DEFAULT_SCRIPTS_DIR, DEFAULT_BUILTIN_SCRIPTS_DIR):
        for suffix in SCRIPT_FILE_SUFFIXES:
            candidate = base_dir / f"{clean}{suffix}"
            if candidate.is_file():
                try:
                    return candidate.read_text(encoding="utf-8")
                except OSError:
                    continue
    return None


def config_to_dsl_call(
    config: (
        ExplorationConfig
        | RealmRaidConfig
        | SoulZoneConfig
        | AwakeningZoneConfig
        | SecretZoneConfig
        | ShikigamiChallengeConfig
        | WantedQuestsConfig
        | EquipSoulsConfig
    ),
) -> tuple[str, dict[str, Any]]:
    """Convert any built-in task config dataclass into `(builtin_script_name, params)`."""
    if isinstance(config, ExplorationConfig):
        return (
            "explore",
            {
                "difficulty": "normal" if config.difficulty == "普通" else "hard",
                "chapters": config.max_chapters,
                "max_battles": config.max_battles,
                "max_stamina": config.max_stamina_consume,
                "min_stamina": config.min_stamina,
                "stop_on_full": config.stop_on_realm_tickets_full,
                "repeat": config.repeat_chapter,
                "buffs": (
                    [b.value for b in config.target_buffs]
                    if config.target_buffs
                    else None
                ),
                "buff_mode": config.buff_match_mode,
                "entry": (
                    (config.chapter_entry_point.x, config.chapter_entry_point.y)
                    if config.chapter_entry_point is not None
                    else None
                ),
                "exit_no_target": config.exit_when_no_target_monsters,
                "retries": config.action_retries,
                "enter_timeout": config.enter_timeout,
                "timeout": config.scene_wait_timeout,
                "preset_team": config.preset_team,
                "bonuses": [b.value for b in config.bonuses] or None,
            },
        )
    if isinstance(config, RealmRaidConfig):
        return (
            "realm_raid",
            {
                "rounds": config.max_rounds,
                "max_battles": config.max_battles,
                "max_attempts": config.max_attempts_per_target,
                "refresh_on_fail": config.refresh_on_target_failed,
                "auto_refresh": config.auto_refresh,
                "skip_failed": config.skip_failed_targets,
                "min_tickets": config.min_tickets,
                "retries": config.action_retries,
                "popup_timeout": config.attack_popup_timeout,
                "timeout": config.scene_wait_timeout,
                "preset_team": config.preset_team,
                "bonuses": [b.value for b in config.bonuses] or None,
            },
        )
    if isinstance(config, SoulZoneConfig):
        return (
            "soul_zone",
            {
                "dungeon": config.dungeon.value,
                "stage": config.stage,
                "max_battles": config.max_battles,
                "max_stamina": config.max_stamina_consume,
                "min_stamina": config.min_stamina,
                "stop_on_storage_full": config.stop_on_storage_full,
                "lock_team": config.ensure_team_locked,
                "auto_battle": config.ensure_auto_battle,
                "max_stage_scrolls": config.max_stage_scrolls,
                "retries": config.action_retries,
                "timeout": config.scene_wait_timeout,
                "preset_team": config.preset_team,
                "bonuses": [b.value for b in config.bonuses] or None,
            },
        )
    if isinstance(config, AwakeningZoneConfig):
        return (
            "awakening_zone",
            {
                "dungeon": config.dungeon.value,
                "stage": config.stage,
                "max_battles": config.max_battles,
                "max_stamina": config.max_stamina_consume,
                "min_stamina": config.min_stamina,
                "lock_team": config.ensure_team_locked,
                "auto_battle": config.ensure_auto_battle,
                "max_stage_scrolls": config.max_stage_scrolls,
                "retries": config.action_retries,
                "timeout": config.scene_wait_timeout,
                "preset_team": config.preset_team,
                "bonuses": [b.value for b in config.bonuses] or None,
            },
        )
    if isinstance(config, SecretZoneConfig):
        return (
            "secret_zone",
            {
                "zone_name": config.zone_name,
                "stage": config.stage,
                "max_battles": config.max_battles,
                "max_stamina": config.max_stamina_consume,
                "min_stamina": config.min_stamina,
                "stop_on_defeat": config.stop_on_defeat,
                "preset_team": config.preset_team,
            },
        )
    if isinstance(config, ShikigamiChallengeConfig):
        return (
            "shikigami_challenge",
            {
                "chapter_name": config.chapter_name,
                "shikigami_name": config.shikigami_name,
                "max_battles": config.max_battles,
                "min_tickets": config.min_tickets,
                "max_tickets": config.max_tickets_consume,
                "stop_on_defeat": config.stop_on_defeat,
                "preset_team": config.preset_team,
            },
        )
    if isinstance(config, WantedQuestsConfig):
        return (
            "wanted_quests",
            {
                "skip_demon_seal": config.skip_demon_seal,
                "allow_challenge_ticket": config.allow_challenge_ticket,
                "max_bounties": config.max_bounties,
                "max_battles": config.max_battles,
                "preset_team": config.preset_team,
            },
        )
    return (
        "equip_souls",
        {
            "team": config.team_name,
            "group": config.group_name,
            "return_after": config.return_after_equip,
            "max_group_scrolls": config.max_group_scrolls,
            "max_team_scrolls": config.max_team_scrolls,
            "retries": config.action_retries,
            "timeout": config.scene_wait_timeout,
        },
    )


class ScriptStore:
    """Loads and saves custom scripts from local JSON and/or a scripts directory (`configs/scripts/*.oas`)."""

    def __init__(
        self,
        path: Optional[Path] = DEFAULT_SCRIPTS_FILE,
        scripts_dir: Optional[Path] = None,
    ) -> None:
        self.path = path
        if scripts_dir is None and path == DEFAULT_SCRIPTS_FILE:
            self.scripts_dir: Optional[Path] = DEFAULT_SCRIPTS_DIR
        else:
            self.scripts_dir = scripts_dir
        self._scripts: dict[str, CustomScript] = {}
        self._json_names: set[str] = set()
        self._last_signature: tuple[tuple[str, int, int], ...] = ()
        self.load()

    def _iter_script_files(self) -> list[Path]:
        if self.scripts_dir is None or not self.scripts_dir.exists():
            return []
        files: list[Path] = []
        for p in sorted(self.scripts_dir.rglob("*")):
            if p.is_file() and p.suffix.lower() in SCRIPT_FILE_SUFFIXES:
                files.append(p)
        return files

    def _compute_signature(self) -> tuple[tuple[str, int, int], ...]:
        entries: list[tuple[str, int, int]] = []
        if self.path is not None and self.path.exists():
            try:
                st = self.path.stat()
                entries.append((str(self.path), st.st_mtime_ns, st.st_size))
            except OSError:
                pass
        for fp in self._iter_script_files():
            try:
                st = fp.stat()
                entries.append((str(fp), st.st_mtime_ns, st.st_size))
            except OSError:
                pass
        return tuple(entries)

    def load(self) -> list[CustomScript]:
        self._scripts.clear()
        self._json_names.clear()
        if self.path is not None and self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception as exc:
                logger.warning("Failed to load custom scripts (%s): %s", self.path, exc)
                raw = None
            if isinstance(raw, list):
                for item in raw:
                    if isinstance(item, dict) and item.get("name") and item.get("code"):
                        name = str(item["name"]).strip()
                        self._scripts[name] = CustomScript(
                            name=name, code=str(item["code"]), source_path=None
                        )
                        self._json_names.add(name)

        if self.scripts_dir is not None and self.scripts_dir.exists():
            for fp in self._iter_script_files():
                try:
                    code = fp.read_text(encoding="utf-8")
                except Exception as exc:
                    logger.warning("Failed to read DSL script file (%s): %s", fp, exc)
                    continue
                if not code.strip():
                    continue
                rel = fp.relative_to(self.scripts_dir).with_suffix("").as_posix()
                name = rel.strip()
                if not name:
                    continue
                self._scripts[name] = CustomScript(
                    name=name, code=code, source_path=fp
                )

        self._last_signature = self._compute_signature()
        return self.list_all()

    def reload_if_changed(self) -> bool:
        """Reload scripts if JSON or any file in `scripts_dir` changed on disk."""
        sig = self._compute_signature()
        if sig == self._last_signature:
            return False
        self.load()
        return True

    def _persist(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = [
            {"name": s.name, "code": s.code}
            for s in self._scripts.values()
            if s.source_path is None or s.name in self._json_names
        ]
        self.path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def list_all(self) -> list[CustomScript]:
        return list(self._scripts.values())

    def get(self, name: str) -> Optional[CustomScript]:
        return self._scripts.get(name)

    def save(self, name: str, code: str) -> CustomScript:
        clean_name = name.strip()
        if not clean_name:
            raise ScriptSyntaxError("Script name cannot be empty")
        validate_script(code)
        existing = self._scripts.get(clean_name)
        source_path = existing.source_path if existing is not None else None
        if source_path is not None:
            source_path.parent.mkdir(parents=True, exist_ok=True)
            source_path.write_text(code, encoding="utf-8")
        else:
            self._json_names.add(clean_name)
        script = CustomScript(name=clean_name, code=code, source_path=source_path)
        self._scripts[clean_name] = script
        self._persist()
        self._last_signature = self._compute_signature()
        return script

    def delete(self, name: str) -> bool:
        if name in self._scripts:
            script = self._scripts.pop(name)
            if script.source_path is not None and script.source_path.exists():
                try:
                    script.source_path.unlink()
                except OSError as exc:
                    logger.warning("Failed to delete script file (%s): %s", script.source_path, exc)
            self._json_names.discard(name)
            self._persist()
            self._last_signature = self._compute_signature()
            return True
        return False


# ---------------------------------------------------------------------------
# Code completion & live hint engine for the built-in script editor
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CompletionItem:
    """Single code-completion candidate for the TUI script editor."""

    label: str
    insert_text: str
    kind: str  # task | method | param | state | func | keyword | value | var
    detail: str = ""
    doc: str = ""


_EXPLORE_PARAMS: tuple[CompletionItem, ...] = (
    CompletionItem("difficulty=", "difficulty=", "param", "'hard'", "Chapter difficulty: 'hard' or 'normal'"),
    CompletionItem("chapters=", "chapters=", "param", "1", "Max chapters per call (0 = unlimited)"),
    CompletionItem("buffs=", "buffs=", "param", "None", "Target buffs: 'exp', 'coin', 'drop' or list"),
    CompletionItem("buff_mode=", "buff_mode=", "param", "'any'", "Buff match mode: 'any' or 'all'"),
    CompletionItem("preset_team=", "preset_team=", "param", "''", "Optional in-battle preset team: 'group/team' or 'team' (empty = no switch)"),
    CompletionItem("bonuses=", "bonuses=", "param", "None", "Smart auto-managed bonuses: ['exp_100', 'coin_100', 'coin_50', 'exp_50']"),
    CompletionItem("stop_on_full=", "stop_on_full=", "param", "True", "Stop when realm tickets reach cap"),
    CompletionItem("max_battles=", "max_battles=", "param", "0", "Max battles per call (0 = unlimited)"),
    CompletionItem("max_stamina=", "max_stamina=", "param", "None", "Max stamina to spend (None = unlimited)"),
    CompletionItem("min_stamina=", "min_stamina=", "param", "3", "Minimum stamina threshold to stop"),
    CompletionItem("repeat=", "repeat=", "param", "True", "Re-enter chapter automatically"),
    CompletionItem("entry=", "entry=", "param", "(1450, 635)", "Chapter entry coordinates (x, y)"),
)

_REALM_PARAMS: tuple[CompletionItem, ...] = (
    CompletionItem("rounds=", "rounds=", "param", "0 / 1", "Max 9-target pages (0 = drain all tickets)"),
    CompletionItem("max_attempts=", "max_attempts=", "param", "2", "Max retries on the same target before refresh"),
    CompletionItem("refresh_on_fail=", "refresh_on_fail=", "param", "True", "Refresh page when target hits max_attempts"),
    CompletionItem("auto_refresh=", "auto_refresh=", "param", "True", "Allow refreshing realm raid board"),
    CompletionItem("min_tickets=", "min_tickets=", "param", "1", "Minimum realm tickets to keep"),
    CompletionItem("max_battles=", "max_battles=", "param", "0", "Max battles per call (0 = unlimited)"),
    CompletionItem("preset_team=", "preset_team=", "param", "''", "Optional in-battle preset team: 'group/team' or 'team' (empty = no switch)"),
    CompletionItem("bonuses=", "bonuses=", "param", "None", "Smart auto-managed bonuses (switched in Courtyard): ['coin_50', 'coin_100', 'exp_100', 'exp_50']"),
)

_SOUL_ZONE_PARAMS: tuple[CompletionItem, ...] = (
    CompletionItem("dungeon=", "dungeon=", "param", "'orochi'", "Dungeon: 'orochi'/八岐大蛇, 'sougenbi'/业原火, 'himiko'/日轮之陨, 'sea'/永生之海"),
    CompletionItem("stage=", "stage=", "param", "'悲鸣'", "Target stage (e.g. '悲鸣', '神罚', '拾层', '痴之阵', '日蚀', '肆层')"),
    CompletionItem("max_battles=", "max_battles=", "param", "1", "Max battles per call (0 = unlimited)"),
    CompletionItem("max_stamina=", "max_stamina=", "param", "None", "Max stamina to spend (None = unlimited)"),
    CompletionItem("min_stamina=", "min_stamina=", "param", "12", "Minimum stamina threshold to stop"),
    CompletionItem("preset_team=", "preset_team=", "param", "''", "Optional in-battle preset team: 'group/team' or 'team' (empty = no switch)"),
    CompletionItem("bonuses=", "bonuses=", "param", "None", "Smart auto-managed bonuses: ['soul', 'coin_50', 'coin_100', 'exp_100', 'exp_50']"),
    CompletionItem("stop_on_storage_full=", "stop_on_storage_full=", "param", "True", "Stop when soul storage reaches cap"),
    CompletionItem("lock_team=", "lock_team=", "param", "True", "Ensure team lock icon is locked before challenge"),
    CompletionItem("auto_battle=", "auto_battle=", "param", "True", "Switch manual battle to auto"),
    CompletionItem("max_stage_scrolls=", "max_stage_scrolls=", "param", "5", "Max stage list swipes"),
)

_AWAKENING_ZONE_PARAMS: tuple[CompletionItem, ...] = (
    CompletionItem("dungeon=", "dungeon=", "param", "'fire'", "Kirin: 'fire'/火麒麟, 'wind'/风麒麟, 'water'/水麒麟, 'thunder'/雷麒麟"),
    CompletionItem("stage=", "stage=", "param", "'拾层'", "Target stage ('壹层'~'拾层')"),
    CompletionItem("max_battles=", "max_battles=", "param", "1", "Max battles per call (0 = unlimited)"),
    CompletionItem("max_stamina=", "max_stamina=", "param", "None", "Max stamina to spend (None = unlimited)"),
    CompletionItem("min_stamina=", "min_stamina=", "param", "6", "Minimum stamina threshold to stop"),
    CompletionItem("preset_team=", "preset_team=", "param", "''", "Optional in-battle preset team: 'group/team' or 'team'"),
    CompletionItem("bonuses=", "bonuses=", "param", "None", "Smart auto-managed bonuses: ['awakening', 'coin_50', 'coin_100', 'exp_100', 'exp_50']"),
    CompletionItem("lock_team=", "lock_team=", "param", "True", "Ensure team lock icon is locked before challenge"),
    CompletionItem("auto_battle=", "auto_battle=", "param", "True", "Switch manual battle to auto"),
    CompletionItem("max_stage_scrolls=", "max_stage_scrolls=", "param", "4", "Max stage list swipes"),
)

_EQUIP_SOULS_PARAMS: tuple[CompletionItem, ...] = (
    CompletionItem("team=", "team=", "param", "str", "Preset team name to equip"),
    CompletionItem("group=", "group=", "param", "''", "Optional preset group name"),
    CompletionItem("return_after=", "return_after=", "param", "True", "Return to previous scene after equipping"),
    CompletionItem("skip_if_same=", "skip_if_same=", "param", "False", "Skip if team is already equipped"),
    CompletionItem("max_group_scrolls=", "max_group_scrolls=", "param", "4", "Max group list swipes"),
    CompletionItem("max_team_scrolls=", "max_team_scrolls=", "param", "6", "Max team list swipes"),
)

_FARM_CYCLE_PARAMS: tuple[CompletionItem, ...] = (
    CompletionItem("until=", "until=", "param", "optional", "Live stop condition expression"),
    CompletionItem("target_stamina=", "target_stamina=", "param", "None", "Stop once stamina_spent reaches target"),
    CompletionItem("max_minutes=", "max_minutes=", "param", "None", "Stop once elapsed_minutes reaches limit"),
    CompletionItem("max_cycles=", "max_cycles=", "param", "0", "Max explore+raid cycles (0 = unlimited)"),
    CompletionItem("explore_team=", "explore_team=", "param", "None", "Soul preset team for exploration"),
    CompletionItem("explore_group=", "explore_group=", "param", "''", "Soul preset group for exploration"),
    CompletionItem("raid_team=", "raid_team=", "param", "None", "Soul preset team for realm raid"),
    CompletionItem("raid_group=", "raid_group=", "param", "''", "Soul preset group for realm raid"),
    CompletionItem("difficulty=", "difficulty=", "param", "'hard'", "Exploration difficulty"),
    CompletionItem("buffs=", "buffs=", "param", "None", "Exploration target buffs"),
    CompletionItem("buff_mode=", "buff_mode=", "param", "'any'", "Exploration buff match mode"),
    CompletionItem("chapters=", "chapters=", "param", "1", "Exploration chapters per step"),
    CompletionItem("max_attempts=", "max_attempts=", "param", "2", "Realm raid retries per target"),
    CompletionItem("refresh_on_fail=", "refresh_on_fail=", "param", "True", "Realm raid refresh on fail"),
    CompletionItem("leave_tickets=", "leave_tickets=", "param", "0", "Stop raiding when tickets <= leave_tickets"),
)

_CONDITION_PARAM = CompletionItem(
    "condition=", "condition=", "param", "optional", "Live boolean condition expression"
)
_MAX_ITER_PARAM = CompletionItem(
    "max_iterations=", "max_iterations=", "param", "200", "Safety cap on loop iterations"
)

_MEMBER_COMPLETIONS: dict[str, tuple[CompletionItem, ...]] = {
    "explore": (
        CompletionItem("run", "run(", "method", "(difficulty='hard', chapters=1, ...)", "Run exploration once"),
        CompletionItem("run_when", "run_when(", "method", "(cond=not tickets_full and has_stamina, ...)", "Run exploration if condition is True"),
        CompletionItem("run_until", "run_until(", "method", "(cond=tickets_full or not has_stamina, ...)", "Loop exploration until condition is True"),
        CompletionItem("run_while", "run_while(", "method", "(cond=has_stamina and not tickets_full, ...)", "Loop exploration while condition is True"),
        CompletionItem("preset", "preset(", "method", "(difficulty='hard', buffs=..., ...)", "Create reusable configured explore preset"),
    ),
    "realm_raid": (
        CompletionItem("run", "run(", "method", "(rounds=0, max_attempts=2, ...)", "Run realm raid (default drains all tickets)"),
        CompletionItem("run_when", "run_when(", "method", "(cond=has_tickets, ...)", "Run realm raid if condition is True"),
        CompletionItem("run_until", "run_until(", "method", "(cond=tickets_empty, ...)", "Loop realm raid until condition is True"),
        CompletionItem("run_while", "run_while(", "method", "(cond=has_tickets, ...)", "Loop realm raid while condition is True"),
        CompletionItem("preset", "preset(", "method", "(max_attempts=2, refresh_on_fail=True, ...)", "Create reusable configured realm_raid preset"),
    ),
    "soul_zone": (
        CompletionItem("run", "run(", "method", "(dungeon='orochi', stage='悲鸣', max_battles=1, ...)", "Run soul zone battles"),
        CompletionItem("run_when", "run_when(", "method", "(cond=has_stamina, dungeon='orochi', ...)", "Run soul zone if condition is True"),
        CompletionItem("run_until", "run_until(", "method", "(cond=not has_stamina, dungeon='orochi', ...)", "Loop soul zone until condition is True"),
        CompletionItem("run_while", "run_while(", "method", "(cond=has_stamina, dungeon='orochi', ...)", "Loop soul zone while condition is True"),
        CompletionItem("preset", "preset(", "method", "(dungeon='orochi', stage='悲鸣', ...)", "Create reusable configured soul_zone preset"),
    ),
    "awakening_zone": (
        CompletionItem("run", "run(", "method", "(dungeon='fire', stage='拾层', max_battles=1, ...)", "Run awakening zone battles"),
        CompletionItem("run_when", "run_when(", "method", "(cond=has_stamina, dungeon='fire', ...)", "Run awakening zone if condition is True"),
        CompletionItem("run_until", "run_until(", "method", "(cond=not has_stamina, dungeon='fire', ...)", "Loop awakening zone until condition is True"),
        CompletionItem("run_while", "run_while(", "method", "(cond=has_stamina, dungeon='fire', ...)", "Loop awakening zone while condition is True"),
        CompletionItem("preset", "preset(", "method", "(dungeon='fire', stage='拾层', ...)", "Create reusable configured awakening_zone preset"),
    ),
    "equip_souls": (
        CompletionItem("run", "run(", "method", "(team, group='', return_after=True)", "Equip preset soul team"),
        CompletionItem("use", "use(", "method", "(team, group='')", "Alias for run() to equip preset team"),
        CompletionItem("ensure", "ensure(", "method", "(team, group='')", "Equip team only if not already active"),
        CompletionItem("run_when", "run_when(", "method", "(cond, team, group='')", "Equip team if condition is True"),
        CompletionItem("preset", "preset(", "method", "(team=..., group=...)", "Create reusable configured equip_souls preset"),
    ),
    "state": (
        CompletionItem("tickets", "tickets", "state", "int | None", "Current realm tickets"),
        CompletionItem("ticket_cap", "ticket_cap", "state", "int", "Realm ticket cap (usually 30)"),
        CompletionItem("tickets_full", "tickets_full", "state", "bool", "True when tickets >= ticket_cap"),
        CompletionItem("tickets_empty", "tickets_empty", "state", "bool", "True when tickets <= 0"),
        CompletionItem("has_tickets", "has_tickets", "state", "bool", "True when tickets > 0 or unknown"),
        CompletionItem("challenge_tickets", "challenge_tickets", "state", "int | None", "Shikigami challenge tickets (auto-probed in Exploration Map)"),
        CompletionItem("orochi_scales", "orochi_scales", "state", "int | None", "Purple Orochi scales / soul storage count (auto-probed in Soul Zone)"),
        CompletionItem("orochi_scales_cap", "orochi_scales_cap", "state", "int", "Soul storage cap (usually 8000)"),
        CompletionItem("golden_scales", "golden_scales", "state", "int | None", "Golden scales / Orochi reverse scales (auto-probed in Soul Zone)"),
        CompletionItem("awakening_high", "awakening_high", "state", "int | None", "Current/last Kirin high-tier awakening materials"),
        CompletionItem("awakening_mid", "awakening_mid", "state", "int | None", "Current/last Kirin mid-tier awakening materials"),
        CompletionItem("awakening_low", "awakening_low", "state", "int | None", "Current/last Kirin low-tier awakening materials"),
        CompletionItem("fire_high", "fire_high", "state", "int | None", "Fire Kirin high-tier awakening materials"),
        CompletionItem("fire_mid", "fire_mid", "state", "int | None", "Fire Kirin mid-tier awakening materials"),
        CompletionItem("fire_low", "fire_low", "state", "int | None", "Fire Kirin low-tier awakening materials"),
        CompletionItem("wind_high", "wind_high", "state", "int | None", "Wind Kirin high-tier awakening materials"),
        CompletionItem("wind_mid", "wind_mid", "state", "int | None", "Wind Kirin mid-tier awakening materials"),
        CompletionItem("wind_low", "wind_low", "state", "int | None", "Wind Kirin low-tier awakening materials"),
        CompletionItem("water_high", "water_high", "state", "int | None", "Water Kirin high-tier awakening materials"),
        CompletionItem("water_mid", "water_mid", "state", "int | None", "Water Kirin mid-tier awakening materials"),
        CompletionItem("water_low", "water_low", "state", "int | None", "Water Kirin low-tier awakening materials"),
        CompletionItem("thunder_high", "thunder_high", "state", "int | None", "Thunder Kirin high-tier awakening materials"),
        CompletionItem("thunder_mid", "thunder_mid", "state", "int | None", "Thunder Kirin mid-tier awakening materials"),
        CompletionItem("thunder_low", "thunder_low", "state", "int | None", "Thunder Kirin low-tier awakening materials"),
        CompletionItem("stamina", "stamina", "state", "int | None", "Last observed stamina"),
        CompletionItem("stamina_consumed", "stamina_consumed", "state", "int", "Total stamina consumed"),
        CompletionItem("has_stamina", "has_stamina", "state", "bool", "True when stamina is sufficient"),
        CompletionItem("total_battles", "total_battles", "state", "int", "Total battles fought"),
        CompletionItem("total_wins", "total_wins", "state", "int", "Total battles won"),
        CompletionItem("total_losses", "total_losses", "state", "int", "Total battles lost"),
        CompletionItem("win_rate", "win_rate", "state", "float", "Realm raid win rate percentage"),
        CompletionItem("elapsed_seconds", "elapsed_seconds", "state", "float", "Active script runtime in seconds (excludes offline/sleep/pause)"),
        CompletionItem("elapsed_minutes", "elapsed_minutes", "state", "float", "Active script runtime in minutes"),
        CompletionItem("elapsed_hours", "elapsed_hours", "state", "float", "Active script runtime in hours"),
        CompletionItem("wall_elapsed_seconds", "wall_elapsed_seconds", "state", "float", "Wall-clock elapsed seconds (includes offline/sleep)"),
        CompletionItem("wall_elapsed_minutes", "wall_elapsed_minutes", "state", "float", "Wall-clock elapsed minutes"),
        CompletionItem("wall_elapsed_hours", "wall_elapsed_hours", "state", "float", "Wall-clock elapsed hours"),
        CompletionItem("clock", "clock", "state", "str", "Current 24h local time as HH:MM"),
        CompletionItem("stamina_per_hour", "stamina_per_hour", "state", "float", "Current stamina consumption rate / hour"),
        CompletionItem("current_team", "current_team", "state", "str", "Last equipped preset team name"),
        CompletionItem("current_group", "current_group", "state", "str", "Last equipped preset group name"),
        CompletionItem("schedule_profile", "schedule_profile", "state", "str", "Current auto-schedule rhythm profile (light/medium/heavy)"),
        CompletionItem("last_stop_reason", "last_stop_reason", "state", "str", "Last task stop reason"),
    ),
}

_STATE_COMPLETIONS: tuple[CompletionItem, ...] = (
    CompletionItem("schedule_profile", "schedule_profile", "state", "str", "当前托管模式（light / medium / heavy）"),
    CompletionItem("tickets", "tickets", "state", "int | None", "Current realm tickets"),
    CompletionItem("ticket_cap", "ticket_cap", "state", "int", "Realm ticket cap (usually 30)"),
    CompletionItem("tickets_full", "tickets_full", "state", "bool", "True when realm tickets are full"),
    CompletionItem("tickets_empty", "tickets_empty", "state", "bool", "True when realm tickets are 0"),
    CompletionItem("has_tickets", "has_tickets", "state", "bool", "True when realm tickets > 0"),
    CompletionItem("challenge_tickets", "challenge_tickets", "state", "int | None", "式神挑战券（未知时自动跳转探索地图读取）"),
    CompletionItem("orochi_scales", "orochi_scales", "state", "int | None", "御魂上限/紫蛇皮（未知时自动跳转八岐大蛇读取）"),
    CompletionItem("orochi_scales_cap", "orochi_scales_cap", "state", "int", "御魂上限（通常 8000）"),
    CompletionItem("golden_scales", "golden_scales", "state", "int | None", "金蛇皮/大蛇的逆鳞（未知时自动跳转八岐大蛇读取）"),
    CompletionItem("awakening_high", "awakening_high", "state", "int | None", "当前/最近麒麟高级觉醒材料"),
    CompletionItem("awakening_mid", "awakening_mid", "state", "int | None", "当前/最近麒麟中级觉醒材料"),
    CompletionItem("awakening_low", "awakening_low", "state", "int | None", "当前/最近麒麟低级觉醒材料"),
    CompletionItem("fire_high", "fire_high", "state", "int | None", "火麒麟·高级业火轮"),
    CompletionItem("fire_mid", "fire_mid", "state", "int | None", "火麒麟·中级业火轮"),
    CompletionItem("fire_low", "fire_low", "state", "int | None", "火麒麟·低级业火轮"),
    CompletionItem("wind_high", "wind_high", "state", "int | None", "风麒麟·高级风转符"),
    CompletionItem("wind_mid", "wind_mid", "state", "int | None", "风麒麟·中级风转符"),
    CompletionItem("wind_low", "wind_low", "state", "int | None", "风麒麟·低级风转符"),
    CompletionItem("water_high", "water_high", "state", "int | None", "水麒麟·高级水灵鲤"),
    CompletionItem("water_mid", "water_mid", "state", "int | None", "水麒麟·中级水灵鲤"),
    CompletionItem("water_low", "water_low", "state", "int | None", "水麒麟·低级水灵鲤"),
    CompletionItem("thunder_high", "thunder_high", "state", "int | None", "雷麒麟·高级天雷鼓"),
    CompletionItem("thunder_mid", "thunder_mid", "state", "int | None", "雷麒麟·中级天雷鼓"),
    CompletionItem("thunder_low", "thunder_low", "state", "int | None", "雷麒麟·低级天雷鼓"),
    CompletionItem("stamina", "stamina", "state", "int | None", "Current stamina"),
    CompletionItem("stamina_spent", "stamina_spent", "state", "int", "Total stamina consumed"),
    CompletionItem("has_stamina", "has_stamina", "state", "bool", "True when stamina is sufficient"),
    CompletionItem("battles", "battles", "state", "int", "Total battles fought"),
    CompletionItem("wins", "wins", "state", "int", "Total wins"),
    CompletionItem("losses", "losses", "state", "int", "Total losses"),
    CompletionItem("win_rate", "win_rate", "state", "float", "Win rate percentage (0-100)"),
    CompletionItem("elapsed_seconds", "elapsed_seconds", "state", "float", "有效活跃秒数（自动扣除离线/休眠/暂停）"),
    CompletionItem("elapsed_minutes", "elapsed_minutes", "state", "float", "有效活跃分钟数"),
    CompletionItem("elapsed_hours", "elapsed_hours", "state", "float", "有效活跃小时数"),
    CompletionItem("wall_elapsed_seconds", "wall_elapsed_seconds", "state", "float", "真实墙上耗时秒数（含离线与休眠）"),
    CompletionItem("wall_elapsed_minutes", "wall_elapsed_minutes", "state", "float", "真实墙上耗时分钟数"),
    CompletionItem("wall_elapsed_hours", "wall_elapsed_hours", "state", "float", "真实墙上耗时小时数"),
    CompletionItem("clock", "clock", "state", "str", "当前 24 小时制本地时间（HH:MM）"),
    CompletionItem("stamina_per_hour", "stamina_per_hour", "state", "float", "Stamina spent per hour"),
    CompletionItem("current_team", "current_team", "state", "str", "Last equipped preset team"),
    CompletionItem("current_group", "current_group", "state", "str", "Last equipped preset group"),
    CompletionItem("last_stop_reason", "last_stop_reason", "state", "str", "Last stop reason"),
)

_HIGH_LEVEL_TOP_COMPLETIONS: tuple[CompletionItem, ...] = (
    CompletionItem("params:", "params:", "keyword", "block", "声明脚本可配置参数（支持单位如 1200 stamina / 2h / orochi '悲鸣'）"),
    CompletionItem("stop when", "stop when ", "keyword", "guard", "全局停止条件，如 stop when elapsed >= 2h or spent >= budget"),
    CompletionItem("keep", "keep ", "keyword", "guard", "全局保底体力，如 keep 300 stamina 或 keep reserve"),
    CompletionItem("whenever", "whenever ", "keyword", "guard", "响应式守护规则，如 whenever tickets full:"),
    CompletionItem("repeat:", "repeat:", "keyword", "loop", "循环块（repeat: / repeat N: / repeat until 条件: / repeat while 条件:）"),
    CompletionItem("task", "task ", "keyword", "block", "定义可复用高层子任务，如 task farm_souls:"),
    CompletionItem("on", "on ", "keyword", "event", "事件处理块或行内兜底（on stamina_low: / on storage_full -> ...）"),
    CompletionItem("finally:", "finally:", "keyword", "block", "脚本结束前始终执行的收尾块（如 return courtyard）"),
    CompletionItem("explore", "explore ", "task", "action", "探索副本（需显式写终止条件）：explore [hard|normal] [(exp, drop)] [with '阵容'] <for N chapters|battles | until ... | while ...>"),
    CompletionItem("raid", "raid ", "task", "action", "结界突破：raid [with '阵容'] [attempts N] [leave N tickets] [for N rounds|battles | until ...]"),
    CompletionItem("orochi", "orochi ", "task", "action", "八岐大蛇：orochi '悲鸣' [with '阵容'] [for N battles | until ...]"),
    CompletionItem("himiko", "himiko ", "task", "action", "日轮之陨：himiko '日蚀' [with '阵容'] [for N battles | until ...]"),
    CompletionItem("sea", "sea ", "task", "action", "永生之海：sea '肆层' [with '阵容'] [for N battles | until ...]"),
    CompletionItem("sougenbi", "sougenbi ", "task", "action", "业原火：sougenbi '痴之阵' [with '阵容'] [for N battles | until ...]"),
    CompletionItem("awaken", "awaken ", "task", "action", "觉醒副本：awaken [fire|wind|water|thunder] '拾层' [with '阵容'] [bonus awakening] [for N battles | until ...]"),
    CompletionItem("secret", "secret ", "task", "action", "秘闻副本：secret ['层数'] [with '阵容'] [for N battles]"),
    CompletionItem("challenge", "challenge ", "task", "action", "式神挑战：challenge ['章节'] ['式神'] [with '阵容'] [for N battles]"),
    CompletionItem("wanted", "wanted", "task", "action", "悬赏封印：wanted [with '阵容'] [for N battles]"),
    CompletionItem("equip", "equip ", "task", "action", "切换御魂预设：equip '分组/阵容'"),
    CompletionItem("run", "run ", "task", "action", "执行已定义 task、soul 参数或外部 .oas 脚本"),
    CompletionItem("schedule", "schedule ", "func", "action", "切换托管模式：schedule light | medium | heavy（或 保守/标准/高强）"),
    CompletionItem("return courtyard", "return courtyard", "func", "action", "返回庭院"),
    CompletionItem("shutdown", "shutdown", "func", "action", "关闭安卓模拟器（ADB 关机 + MuMu 优雅退出兜底）"),
    CompletionItem("shutdown emulator", "shutdown emulator", "func", "action", "关闭安卓模拟器（等同 shutdown）"),
    CompletionItem("refresh", "refresh ", "func", "action", "主动刷新实时资源状态，如 refresh soul / refresh fire / refresh"),
    CompletionItem("wait", "wait ", "func", "action", "等待时长，如 wait 3s 或 wait 500ms"),
    CompletionItem("log", "log ", "func", "action", "输出日志，如 log f'已耗体力 {stamina_spent}'"),
    CompletionItem("stop", "stop", "keyword", "control", "提前安全结束脚本（可选附带原因文本）"),
)

_TOP_LEVEL_COMPLETIONS: tuple[CompletionItem, ...] = (
    *_HIGH_LEVEL_TOP_COMPLETIONS,
    CompletionItem("if", "if ", "keyword", "branch", "条件分支"),
    CompletionItem("elif", "elif ", "keyword", "branch", "否则如果分支"),
    CompletionItem("else:", "else:", "keyword", "branch", "否则分支"),
    CompletionItem("and", "and ", "keyword", "logic", "逻辑与"),
    CompletionItem("or", "or ", "keyword", "logic", "逻辑或"),
    CompletionItem("not", "not ", "keyword", "logic", "逻辑非"),
    *_STATE_COMPLETIONS,
    CompletionItem("elapsed", "elapsed", "state", "seconds", "高层别名：有效活跃秒数（自动扣除离线/休眠，可与 2h / 90m 比较）"),
    CompletionItem("wall_elapsed", "wall_elapsed", "state", "seconds", "高层别名：真实墙上耗时秒数（含离线与休眠，如 wall_elapsed >= 24h）"),
    CompletionItem("after", "after ", "func", "HH:MM", "时钟谓词：当前时间晚于或等于指定时刻，如 after 23:30"),
    CompletionItem("before", "before ", "func", "HH:MM", "时钟谓词：当前时间早于指定时刻，如 before 08:00"),
    CompletionItem("between", "between ", "func", "HH:MM and HH:MM", "时钟谓词：当前时间处于区间内（支持跨午夜），如 between 23:00 and 07:00"),
    CompletionItem("spent", "spent", "state", "int", "高层别名：累计消耗体力（等同 stamina_spent）"),
    CompletionItem("stamina_low", "stamina_low", "state", "bool", "体力触及 keep 保底线或不足"),
    CompletionItem("realm_raid", "realm_raid", "task", "task", "底层结界突破对象"),
    CompletionItem("soul_zone", "soul_zone", "task", "task", "底层御魂副本对象"),
    CompletionItem("awakening_zone", "awakening_zone", "task", "task", "底层觉醒材料副本对象"),
    CompletionItem("equip_souls", "equip_souls", "task", "task", "底层御魂切换对象"),
    CompletionItem("farm_cycle", "farm_cycle(", "func", "(until, ...)", "底层探索↔突破循环函数"),
    CompletionItem("param", "param(", "func", "(name, default=None)", "读取输入参数"),
    CompletionItem("run_script", "run_script(", "func", "(name, **params)", "调用其他 .oas 脚本"),
    CompletionItem("state", "state", "state", "object", "实时状态对象"),
    CompletionItem("return_courtyard", "return_courtyard()", "func", "()", "返回庭院"),
    CompletionItem("def", "def ", "keyword", "func", "定义函数"),
    CompletionItem("return", "return ", "keyword", "control", "函数返回值"),
    CompletionItem("while", "while ", "keyword", "loop", "条件循环"),
    CompletionItem("for", "for ", "keyword", "loop", "遍历循环"),
    CompletionItem("range", "range(", "func", "(n)", "整数序列"),
    CompletionItem("break", "break", "keyword", "control", "跳出循环"),
    CompletionItem("continue", "continue", "keyword", "control", "继续下一轮循环"),
    CompletionItem("True", "True", "value", "bool", "布尔真"),
    CompletionItem("False", "False", "value", "bool", "布尔假"),
)

_HL_EXPLORE_MODIFIERS: tuple[CompletionItem, ...] = (
    CompletionItem("hard", "hard ", "value", "difficulty", "困难难度（默认）"),
    CompletionItem("normal", "normal ", "value", "difficulty", "普通难度"),
    CompletionItem("(exp, drop)", "(exp, drop) ", "value", "buffs", "优先打经验 + 掉落怪"),
    CompletionItem("(exp)", "(exp) ", "value", "buffs", "只打经验怪"),
    CompletionItem("(drop)", "(drop) ", "value", "buffs", "只打掉落怪"),
    CompletionItem("(coin)", "(coin) ", "value", "buffs", "只打金币怪"),
    CompletionItem("with", "with ", "keyword", "team", "指定 preset_team，如 with \"默认/探索\""),
    CompletionItem("bonus", "bonus ", "keyword", "bonuses", "智能管理加成，如 bonus (exp100, coin100)"),
    CompletionItem("for", "for ", "keyword", "limit", "指定刷取数量，如 for 2 chapters 或 for 10 battles"),
    CompletionItem("until", "until ", "keyword", "cond", "循环直到条件满足，如 until tickets full"),
    CompletionItem("while", "while ", "keyword", "cond", "条件为真时持续刷，如 while has_stamina"),
)

_HL_RAID_MODIFIERS: tuple[CompletionItem, ...] = (
    CompletionItem("with", "with ", "keyword", "team", "指定 preset_team，如 with \"默认/结界突破\""),
    CompletionItem("bonus", "bonus ", "keyword", "bonuses", "智能管理加成（自动回庭院切换），如 bonus coin100"),
    CompletionItem("attempts", "attempts ", "keyword", "retry", "同目标最大尝试次数，如 attempts 2"),
    CompletionItem("leave", "leave ", "keyword", "keep", "保留突破券数量，如 leave 5 tickets"),
    CompletionItem("for", "for ", "keyword", "limit", "指定轮数或场数，如 for 2 rounds / for 9 battles"),
    CompletionItem("until", "until ", "keyword", "cond", "循环直到条件满足，如 until tickets == 0"),
    CompletionItem("while", "while ", "keyword", "cond", "条件为真时持续突破，如 while has_tickets"),
)

_HL_SOUL_MODIFIERS: tuple[CompletionItem, ...] = (
    CompletionItem("with", "with ", "keyword", "team", "指定 preset_team，如 with \"御魂/魂土\""),
    CompletionItem("bonus", "bonus ", "keyword", "bonuses", "智能管理加成，如 bonus soul 或 bonus (soul, coin100)"),
    CompletionItem("for", "for ", "keyword", "limit", "指定刷取场数，如 for 15 battles"),
    CompletionItem("until", "until ", "keyword", "cond", "循环直到条件满足，如 until stamina_low"),
    CompletionItem("while", "while ", "keyword", "cond", "条件为真时持续刷，如 while has_stamina"),
)

_HL_SOUL_STAGE_COMPLETIONS: dict[str, tuple[CompletionItem, ...]] = {
    "orochi": (
        CompletionItem('"悲鸣"', '"悲鸣" ', "value", "魂土", "八岐大蛇·悲鸣（魂土）"),
        CompletionItem('"神罚"', '"神罚" ', "value", "魂王", "八岐大蛇·神罚（魂王）"),
        CompletionItem('"拾层"', '"拾层" ', "value", "魂十", "八岐大蛇·拾层（魂十）"),
    ),
    "himiko": (
        CompletionItem('"日蚀"', '"日蚀" ', "value", "日轮", "日轮之陨·日蚀"),
        CompletionItem('"叁层"', '"叁层" ', "value", "日轮", "日轮之陨·叁层"),
    ),
    "sea": (
        CompletionItem('"肆层"', '"肆层" ', "value", "永生之海", "永生之海·肆层"),
        CompletionItem('"叁层"', '"叁层" ', "value", "永生之海", "永生之海·叁层"),
    ),
    "sougenbi": (
        CompletionItem('"痴之阵"', '"痴之阵" ', "value", "业原火", "业原火·痴之阵"),
        CompletionItem('"嗔之阵"', '"嗔之阵" ', "value", "业原火", "业原火·嗔之阵"),
        CompletionItem('"贪之阵"', '"贪之阵" ', "value", "业原火", "业原火·贪之阵"),
    ),
}

_HL_AWAKEN_MODIFIERS: tuple[CompletionItem, ...] = (
    CompletionItem("fire", "fire ", "value", "业火轮", "火麒麟（业火轮）"),
    CompletionItem("wind", "wind ", "value", "风转符", "风麒麟（风转符）"),
    CompletionItem("water", "water ", "value", "水灵鲤", "水麒麟（水灵鲤）"),
    CompletionItem("thunder", "thunder ", "value", "天雷鼓", "雷麒麟（天雷鼓）"),
    CompletionItem('"拾层"', '"拾层" ', "value", "层数", "觉醒拾层"),
    CompletionItem("with", "with ", "keyword", "team", "指定 preset_team，如 with '觉醒/速刷'"),
    CompletionItem("bonus", "bonus ", "keyword", "bonuses", "智能管理加成，如 bonus awakening"),
    CompletionItem("for", "for ", "keyword", "limit", "指定刷取场数，如 for 10 battles"),
    CompletionItem("until", "until ", "keyword", "cond", "循环直到条件满足，如 until stamina is empty"),
    CompletionItem("while", "while ", "keyword", "cond", "条件为真时持续刷，如 while stamina is not empty"),
)

_HL_SIMPLE_BATTLE_MODIFIERS: tuple[CompletionItem, ...] = (
    CompletionItem("with", "with ", "keyword", "team", "指定 preset_team，如 with '分组/阵容'"),
    CompletionItem("for", "for ", "keyword", "limit", "指定战斗场数，如 for 10 battles"),
)

_HL_CONDITION_COMPLETIONS: tuple[CompletionItem, ...] = (
    CompletionItem("elapsed", "elapsed ", "state", "seconds", "有效活跃时长（扣除离线/休眠，如 elapsed >= 4h）"),
    CompletionItem("wall_elapsed", "wall_elapsed ", "state", "seconds", "真实墙上耗时（含离线/休眠，如 wall_elapsed >= 24h）"),
    CompletionItem("after", "after ", "func", "HH:MM", "时钟谓词：晚于或等于某时刻（如 after 23:30）"),
    CompletionItem("before", "before ", "func", "HH:MM", "时钟谓词：早于某时刻（如 before 08:00）"),
    CompletionItem("between", "between ", "func", "HH:MM and HH:MM", "时钟谓词：时间区间内（支持跨午夜，如 between 23:00 and 07:00）"),
    CompletionItem("clock", "clock ", "state", "HH:MM", "当前 24h 时刻比较（如 clock >= 23:30）"),
    CompletionItem("spent", "spent ", "state", "stamina", "累计消耗体力（如 spent >= 1200 stamina）"),
    CompletionItem("tickets full", "tickets full", "state", "bool", "突破券已满（30/30）"),
    CompletionItem("tickets empty", "tickets empty", "state", "bool", "突破券已清空（== 0）"),
    CompletionItem("tickets is empty", "tickets is empty", "state", "bool", "突破券已清空（== 0）"),
    CompletionItem("tickets is not empty", "tickets is not empty", "state", "bool", "仍有突破券（未知时放行）"),
    CompletionItem("stamina is empty", "stamina is empty", "state", "bool", "体力不足（等同 not has_stamina）"),
    CompletionItem("stamina is not empty", "stamina is not empty", "state", "bool", "仍有足够体力（等同 has_stamina）"),
    CompletionItem("stamina_low", "stamina_low", "state", "bool", "体力触及 keep 保底线或不足"),
    CompletionItem("tickets", "tickets ", "state", "int", "当前突破券数量"),
    CompletionItem("challenge_tickets", "challenge_tickets ", "state", "int", "式神挑战券数量（按需自动跳转探索地图读取）"),
    CompletionItem("orochi_scales", "orochi_scales ", "state", "int", "御魂上限/紫蛇皮数量（按需自动跳转八岐大蛇读取）"),
    CompletionItem("golden_scales", "golden_scales ", "state", "int", "金蛇皮/大蛇的逆鳞数量（按需自动跳转八岐大蛇读取）"),
    CompletionItem("fire_high", "fire_high ", "state", "int", "火麒麟高级材料（按需自动跳转觉醒详情页读取）"),
    CompletionItem("wind_high", "wind_high ", "state", "int", "风麒麟高级材料（按需自动跳转觉醒详情页读取）"),
    CompletionItem("water_high", "water_high ", "state", "int", "水麒麟高级材料（按需自动跳转觉醒详情页读取）"),
    CompletionItem("thunder_high", "thunder_high ", "state", "int", "雷麒麟高级材料（按需自动跳转觉醒详情页读取）"),
    CompletionItem("stamina", "stamina ", "state", "int", "当前剩余体力"),
    CompletionItem("has_stamina", "has_stamina", "state", "bool", "仍有足够体力"),
    CompletionItem("has_tickets", "has_tickets", "state", "bool", "仍有突破券"),
    CompletionItem("battles", "battles ", "state", "int", "累计战斗场数"),
    CompletionItem("wins", "wins ", "state", "int", "累计胜场"),
    CompletionItem("win_rate", "win_rate ", "state", "float", "突破胜率百分比"),
    CompletionItem("and", "and ", "keyword", "logic", "逻辑与"),
    CompletionItem("or", "or ", "keyword", "logic", "逻辑或"),
    CompletionItem("not", "not ", "keyword", "logic", "逻辑非"),
)

_HL_EVENT_COMPLETIONS: tuple[CompletionItem, ...] = (
    CompletionItem("storage_full", "storage_full", "event", "御魂满仓", "御魂上限已满时触发（常用于行内 on storage_full -> ...）"),
    CompletionItem("stamina_low", "stamina_low", "event", "体力触底", "体力触及 keep 保底线或耗尽时触发（常用于顶层 on stamina_low:）"),
    CompletionItem("realm_tickets_full", "realm_tickets_full", "event", "满突破券", "探索时突破券已满停止"),
    CompletionItem("no_tickets", "no_tickets", "event", "无突破券", "突破券不足时触发"),
    CompletionItem("insufficient_stamina", "insufficient_stamina", "event", "体力不足", "体力不足时触发"),
)

_HL_PARAM_VALUE_COMPLETIONS: tuple[CompletionItem, ...] = (
    CompletionItem("1200 stamina", "1200 stamina", "value", "体力", "体力预算单位（自动编译为 1200）"),
    CompletionItem("300 stamina", "300 stamina", "value", "体力", "保底体力单位（自动编译为 300）"),
    CompletionItem("2h", "2h", "value", "时长", "小时时长字面量（自动编译为秒）"),
    CompletionItem("90m", "90m", "value", "时长", "分钟时长字面量（自动编译为秒）"),
    CompletionItem('orochi "悲鸣"', 'orochi "悲鸣"', "value", "御魂", "八岐大蛇·悲鸣（魂土）副本规格"),
    CompletionItem('orochi "神罚"', 'orochi "神罚"', "value", "御魂", "八岐大蛇·神罚（魂王）副本规格"),
    CompletionItem('himiko "日蚀"', 'himiko "日蚀"', "value", "御魂", "日轮之陨·日蚀副本规格"),
    CompletionItem('sea "肆层"', 'sea "肆层"', "value", "御魂", "永生之海·肆层副本规格"),
    CompletionItem('sougenbi "痴之阵"', 'sougenbi "痴之阵"', "value", "御魂", "业原火·痴之阵副本规格"),
)

_HL_CLAUSE_HINTS: dict[str, str] = {
    "params": "语法: params: 下方缩进写 `名称 = 默认值`（支持 1200 stamina / 2h / orochi \"悲鸣\"）",
    "stop when": "语法: stop when <条件>  例: stop when elapsed >= 2h or spent >= budget",
    "keep": "语法: keep <体力值>  例: keep 300 stamina 或 keep reserve",
    "whenever": "语法: whenever <条件>:  例: whenever tickets full:（满足时自动插队执行）",
    "repeat": "语法: repeat: / repeat N: / repeat until <条件>: / repeat while <条件>:",
    "task": "语法: task <名称>:  定义可复用高层子任务，之后用 `run <名称>` 或直接 `<名称>` 调用",
    "on": "语法: 顶层 `on stamina_low:` 或动作缩进下 `on storage_full -> <兜底动作>`",
    "finally": "语法: finally:  脚本结束前始终执行（常放 log / return courtyard）",
    "explore": "语法: explore [hard|normal] [(exp, drop)] [with \"分组/阵容\"] [bonus (exp100, coin100)] <for N chapters|battles | until/while 条件>（必须显式指定终止条件）",
    "raid": "语法: raid [with \"分组/阵容\"] [bonus coin100] [attempts N] [leave N tickets] [for N rounds|battles | until/while 条件]",
    "orochi": "语法: orochi \"悲鸣\" [with \"分组/阵容\"] [bonus soul] [for N battles | until/while 条件]",
    "himiko": "语法: himiko \"日蚀\" [with \"分组/阵容\"] [bonus (soul, coin100)] [for N battles | until/while 条件]",
    "sea": "语法: sea \"肆层\" [with \"分组/阵容\"] [bonus soul] [for N battles | until/while 条件]",
    "sougenbi": "语法: sougenbi \"痴之阵\" [with \"分组/阵容\"] [bonus coin100] [for N battles | until/while 条件]",
    "awaken": "语法: awaken [fire|wind|water|thunder] ['拾层'] [with '分组/阵容'] [bonus awakening] [for N battles | until/while 条件]",
    "awakening": "语法: awakening [fire|wind|water|thunder] ['拾层'] [with '分组/阵容'] [bonus awakening] [for N battles | until/while 条件]",
    "secret": "语法: secret ['层数'] [with '分组/阵容'] [for N battles]",
    "challenge": "语法: challenge ['章节'] ['式神'] [with '分组/阵容'] [for N battles]",
    "wanted": "语法: wanted [with '分组/阵容'] [for N battles]",
    "equip": "语法: equip \"分组/阵容\"  切换御魂预设（当前已是该阵容时自动跳过）",
    "run": "语法: run <soul参数|task名|脚本名> [with \"分组/阵容\"] [bonus ...] [for N battles|chapters|rounds]",
    "schedule": "语法: schedule light | medium | heavy  切换全自动托管模式（也支持 保守/标准/高强）",
    "return courtyard": "语法: return courtyard  导航返回庭院",
    "shutdown": "语法: shutdown / shutdown emulator  关闭安卓模拟器（常写在 finally: 收尾块中）",
    "shutdown emulator": "语法: shutdown emulator  关闭安卓模拟器（等同 shutdown）",
    "refresh": "语法: refresh [all|stamina|tickets|challenge_tickets|soul|fire|wind|water|thunder]  主动刷新实时资源",
    "wait": "语法: wait <时长>  例: wait 3s 或 wait 500ms",
    "log": "语法: log <消息>  例: log f\"完成 {battles} 场, 耗体 {stamina_spent}\"",
}

_CALL_SIGNATURES: dict[str, str] = {
    "explore.run": "explore.run(difficulty='hard', chapters=1, buffs=None, preset_team='', bonuses=None, stop_on_full=True, max_stamina=None)",
    "explore.run_when": "explore.run_when(cond, difficulty='hard', chapters=1, buffs=None, preset_team='', bonuses=None)  # default: not tickets_full and has_stamina",
    "explore.run_until": "explore.run_until(cond, difficulty='hard', chapters=1, buffs=None, preset_team='', bonuses=None)  # default: tickets_full or not has_stamina",
    "explore.run_while": "explore.run_while(cond, difficulty='hard', chapters=1, buffs=None, preset_team='', bonuses=None)  # default: has_stamina and not tickets_full",
    "explore.preset": "explore.preset(difficulty='hard', chapters=1, buffs=None, preset_team='', bonuses=None, ...) -> reusable explore preset",
    "realm_raid.run": "realm_raid.run(rounds=0, max_attempts=2, refresh_on_fail=True, auto_refresh=True, min_tickets=1, preset_team='', bonuses=None)",
    "realm_raid.run_when": "realm_raid.run_when(cond, rounds=0, max_attempts=2, refresh_on_fail=True, preset_team='', bonuses=None)  # default: has_tickets",
    "realm_raid.run_until": "realm_raid.run_until(cond, rounds=1/step, max_attempts=2, refresh_on_fail=True, preset_team='', bonuses=None)  # default: tickets_empty",
    "realm_raid.run_while": "realm_raid.run_while(cond, rounds=1/step, max_attempts=2, refresh_on_fail=True, preset_team='', bonuses=None)  # default: has_tickets",
    "realm_raid.preset": "realm_raid.preset(rounds=0, max_attempts=2, refresh_on_fail=True, preset_team='', bonuses=None, ...) -> reusable realm_raid preset",
    "soul_zone.run": "soul_zone.run(dungeon='orochi', stage='悲鸣', max_battles=1, max_stamina=None, preset_team='', bonuses=None, stop_on_storage_full=True, lock_team=True)",
    "soul_zone.run_when": "soul_zone.run_when(cond, dungeon='orochi', stage='悲鸣', ...)  # default: has_stamina",
    "soul_zone.run_until": "soul_zone.run_until(cond, dungeon='orochi', stage='悲鸣', ...)  # default: not has_stamina",
    "soul_zone.run_while": "soul_zone.run_while(cond, dungeon='orochi', stage='悲鸣', ...)  # default: has_stamina",
    "soul_zone.preset": "soul_zone.preset(dungeon='orochi', stage='悲鸣', ...) -> reusable soul_zone preset",
    "awakening_zone.run": "awakening_zone.run(dungeon='fire', stage='拾层', max_battles=1, max_stamina=None, preset_team='', bonuses=None, lock_team=True)",
    "awakening_zone.run_when": "awakening_zone.run_when(cond, dungeon='fire', stage='拾层', ...)  # default: has_stamina",
    "awakening_zone.run_until": "awakening_zone.run_until(cond, dungeon='fire', stage='拾层', ...)  # default: not has_stamina",
    "awakening_zone.run_while": "awakening_zone.run_while(cond, dungeon='fire', stage='拾层', ...)  # default: has_stamina",
    "awakening_zone.preset": "awakening_zone.preset(dungeon='fire', stage='拾层', ...) -> reusable awakening_zone preset",
    "equip_souls.run": "equip_souls.run(team, group='', return_after=True, skip_if_same=False)",
    "equip_souls.use": "equip_souls.use(team, group='', return_after=True) — Equip preset soul team",
    "equip_souls.ensure": "equip_souls.ensure(team, group='', return_after=True) — Equip only if not already active",
    "equip_souls.run_when": "equip_souls.run_when(cond, team, group='', return_after=True)",
    "equip_souls.preset": "equip_souls.preset(team=..., group='', return_after=True) -> reusable equip_souls preset",
    "farm_cycle": "farm_cycle(until, target_stamina=None, max_minutes=None, max_cycles=0, explore_team=None, raid_team=None, buffs=None)",
    "param": "param(name, default=None) -> value of input parameter or default",
    "run_script": "run_script(name, **params) -> run another built-in or user .oas script",
    "refresh": "refresh(target='all') — 主动跳转至对应场景刷新实时资源状态（如 'soul', 'fire', 'challenge_tickets'）",
    "wait": "wait(seconds=1.0) — Pause execution for N seconds",
    "log": "log(*args) — Log custom text, or current status summary when empty",
    "stop": "stop(reason='') — Cleanly stop script execution early",
    "return_courtyard": "return_courtyard() — Navigate back to Courtyard",
    "shutdown_emulator": "shutdown_emulator() — Shut down Android emulator (ADB + macOS graceful quit fallback)",
    "range": "range(stop) or range(start, stop)",
}

_PARAM_HINTS: dict[str, str] = {
    item.label.rstrip("="): f"{item.label}{item.detail} — {item.doc}"
    for item in (
        *_EXPLORE_PARAMS,
        *_REALM_PARAMS,
        *_SOUL_ZONE_PARAMS,
        *_AWAKENING_ZONE_PARAMS,
        *_EQUIP_SOULS_PARAMS,
        *_FARM_CYCLE_PARAMS,
        _CONDITION_PARAM,
        _MAX_ITER_PARAM,
    )
}

_SYMBOL_HINTS: dict[str, str] = {
    item.label: f"{item.label} ({item.detail}) — {item.doc}"
    for item in _TOP_LEVEL_COMPLETIONS
}

_PARAM_VALUE_COMPLETIONS: dict[str, tuple[CompletionItem, ...]] = {
    "difficulty": (
        CompletionItem("'hard'", "'hard'", "value", "default", "Hard chapter difficulty"),
        CompletionItem("'normal'", "'normal'", "value", "str", "Normal chapter difficulty"),
    ),
    "buffs": (
        CompletionItem("'exp'", "'exp'", "value", "buff", "EXP bonus monster"),
        CompletionItem("'coin'", "'coin'", "value", "buff", "Coin bonus monster"),
        CompletionItem("'drop'", "'drop'", "value", "buff", "Drop bonus monster"),
        CompletionItem("['exp', 'drop']", "['exp', 'drop']", "value", "list", "EXP + Drop buffs"),
    ),
    "bonuses": (
        CompletionItem("'soul'", "'soul'", "value", "bonus", "御魂掉落加成"),
        CompletionItem("'coin_50'", "'coin_50'", "value", "bonus", "金币50%加成"),
        CompletionItem("'coin_100'", "'coin_100'", "value", "bonus", "金币100%加成"),
        CompletionItem("'exp_100'", "'exp_100'", "value", "bonus", "经验100%加成"),
        CompletionItem("'exp_50'", "'exp_50'", "value", "bonus", "经验50%加成"),
        CompletionItem("'awakening'", "'awakening'", "value", "bonus", "觉醒材料加成"),
        CompletionItem("['exp_100', 'coin_100']", "['exp_100', 'coin_100']", "value", "list", "经验100% + 金币100%加成"),
    ),
    "buff_mode": (
        CompletionItem("'any'", "'any'", "value", "default", "Match any selected buff"),
        CompletionItem("'all'", "'all'", "value", "str", "Require all selected buffs"),
    ),
    "stop_on_full": (
        CompletionItem("True", "True", "value", "default", "Stop when tickets are full"),
        CompletionItem("False", "False", "value", "bool", "Keep exploring even when full"),
    ),
    "repeat": (
        CompletionItem("True", "True", "value", "default", "Re-enter chapter automatically"),
        CompletionItem("False", "False", "value", "bool", "Stop after 1 chapter"),
    ),
    "refresh_on_fail": (
        CompletionItem("True", "True", "value", "default", "Refresh page on target failure"),
        CompletionItem("False", "False", "value", "bool", "Do not refresh on failure"),
    ),
    "auto_refresh": (
        CompletionItem("True", "True", "value", "default", "Allow auto-refreshing board"),
        CompletionItem("False", "False", "value", "bool", "Disable auto-refresh"),
    ),
    "return_after": (
        CompletionItem("True", "True", "value", "default", "Return to previous scene after equipping"),
        CompletionItem("False", "False", "value", "bool", "Stay in Shikigami Records"),
    ),
    "skip_if_same": (
        CompletionItem("True", "True", "value", "bool", "Skip if team is already equipped"),
        CompletionItem("False", "False", "value", "default", "Always verify and equip"),
    ),
    "dungeon": (
        CompletionItem("'orochi'", "'orochi'", "value", "default", "八岐大蛇 (魂一~魂十/悲鸣/神罚)"),
        CompletionItem("'sougenbi'", "'sougenbi'", "value", "str", "业原火 (贪/嗔/痴之阵)"),
        CompletionItem("'himiko'", "'himiko'", "value", "str", "日轮之陨 / 卑弥呼 (壹~叁/日蚀)"),
        CompletionItem("'sea'", "'sea'", "value", "str", "永生之海 (壹~肆层)"),
    ),
    "stage": (
        CompletionItem("'悲鸣'", "'悲鸣'", "value", "orochi", "八岐大蛇·悲鸣 (魂土)"),
        CompletionItem("'神罚'", "'神罚'", "value", "orochi", "八岐大蛇·神罚 (魂王)"),
        CompletionItem("'拾层'", "'拾层'", "value", "orochi", "八岐大蛇·拾层 (魂十)"),
        CompletionItem("'痴之阵'", "'痴之阵'", "value", "sougenbi", "业原火·痴之阵"),
        CompletionItem("'日蚀'", "'日蚀'", "value", "himiko", "日轮之陨·日蚀"),
        CompletionItem("'肆层'", "'肆层'", "value", "sea", "永生之海·肆层"),
    ),
    "stop_on_storage_full": (
        CompletionItem("True", "True", "value", "default", "Stop when soul storage is full"),
        CompletionItem("False", "False", "value", "bool", "Keep running even if storage is full"),
    ),
    "lock_team": (
        CompletionItem("True", "True", "value", "default", "Ensure team lock icon is locked"),
        CompletionItem("False", "False", "value", "bool", "Do not touch team lock"),
    ),
    "auto_battle": (
        CompletionItem("True", "True", "value", "default", "Ensure auto battle in combat"),
        CompletionItem("False", "False", "value", "bool", "Keep current battle mode"),
    ),
}

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ASSIGN_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", re.MULTILINE)
_DEF_RE = re.compile(r"^\s*def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(", re.MULTILINE)
_TASK_DEF_RE = re.compile(r"^\s*task\s+([A-Za-z_][A-Za-z0-9_]*)\s*:", re.MULTILINE)
_PRESET_RE = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(explore|realm_raid|soul_zone|awakening_zone|equip_souls)\.preset\s*\(",
    re.MULTILINE,
)


def _infer_preset_types(code: str) -> dict[str, str]:
    """Infer task type for variables bound via `x = explore.preset(...)`."""
    return {m.group(1): m.group(2) for m in _PRESET_RE.finditer(code)}


def _find_enclosing_call(text_before_cursor: str) -> Optional[tuple[str, str]]:
    """Return `(callee_name, args_text)` if cursor is inside an unclosed call `(...)`."""
    depth = 0
    in_quote: Optional[str] = None
    open_idx = -1
    for idx in range(len(text_before_cursor) - 1, -1, -1):
        ch = text_before_cursor[idx]
        if in_quote is not None:
            if ch == in_quote and (idx == 0 or text_before_cursor[idx - 1] != "\\"):
                in_quote = None
            continue
        if ch in ("'", '"'):
            in_quote = ch
            continue
        if ch == ")":
            depth += 1
        elif ch == "(":
            if depth == 0:
                open_idx = idx
                break
            depth -= 1
    if open_idx < 0:
        return None
    before_paren = text_before_cursor[:open_idx].rstrip()
    m = re.search(r"([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)$", before_paren)
    if not m:
        return None
    return m.group(1), text_before_cursor[open_idx + 1 :]


def _resolve_callee(callee: str, preset_types: dict[str, str]) -> str:
    if "." in callee:
        obj, method = callee.split(".", 1)
        if obj in preset_types:
            return f"{preset_types[obj]}.{method}"
    return callee


def _params_for_callee(callee: str) -> tuple[CompletionItem, ...]:
    if callee in ("explore.run", "explore.preset"):
        return _EXPLORE_PARAMS
    if callee == "explore.run_when":
        return (_CONDITION_PARAM, *_EXPLORE_PARAMS)
    if callee in ("explore.run_until", "explore.run_while"):
        return (_CONDITION_PARAM, *_EXPLORE_PARAMS, _MAX_ITER_PARAM)
    if callee in ("realm_raid.run", "realm_raid.preset"):
        return _REALM_PARAMS
    if callee == "realm_raid.run_when":
        return (_CONDITION_PARAM, *_REALM_PARAMS)
    if callee in ("realm_raid.run_until", "realm_raid.run_while"):
        return (_CONDITION_PARAM, *_REALM_PARAMS, _MAX_ITER_PARAM)
    if callee in ("soul_zone.run", "soul_zone.preset"):
        return _SOUL_ZONE_PARAMS
    if callee == "soul_zone.run_when":
        return (_CONDITION_PARAM, *_SOUL_ZONE_PARAMS)
    if callee in ("soul_zone.run_until", "soul_zone.run_while"):
        return (_CONDITION_PARAM, *_SOUL_ZONE_PARAMS, _MAX_ITER_PARAM)
    if callee in ("awakening_zone.run", "awakening_zone.preset"):
        return _AWAKENING_ZONE_PARAMS
    if callee == "awakening_zone.run_when":
        return (_CONDITION_PARAM, *_AWAKENING_ZONE_PARAMS)
    if callee in ("awakening_zone.run_until", "awakening_zone.run_while"):
        return (_CONDITION_PARAM, *_AWAKENING_ZONE_PARAMS, _MAX_ITER_PARAM)
    if callee in ("equip_souls.run", "equip_souls.use", "equip_souls.ensure", "equip_souls.preset"):
        return _EQUIP_SOULS_PARAMS
    if callee == "equip_souls.run_when":
        return (_CONDITION_PARAM, *_EQUIP_SOULS_PARAMS)
    if callee == "farm_cycle":
        return _FARM_CYCLE_PARAMS
    return ()


def _filter_items(items: list[CompletionItem], prefix: str) -> list[CompletionItem]:
    if not prefix:
        return items
    low = prefix.lower()
    starts = [it for it in items if it.label.lower().startswith(low)]
    contains = [it for it in items if low in it.label.lower() and it not in starts]
    return starts + contains


def _collect_user_symbols(code: str) -> list[CompletionItem]:
    known = {it.label.rstrip(":") for it in _TOP_LEVEL_COMPLETIONS}
    items: list[CompletionItem] = []
    seen: set[str] = set()
    for task_name in dict.fromkeys(_TASK_DEF_RE.findall(code)):
        if task_name not in known and task_name not in seen:
            seen.add(task_name)
            items.append(CompletionItem(task_name, task_name, "task", "task", "脚本内定义的高层子任务"))
    for fn_name in dict.fromkeys(_DEF_RE.findall(code)):
        if fn_name not in known and fn_name not in seen:
            seen.add(fn_name)
            items.append(CompletionItem(fn_name, f"{fn_name}(", "func", "def", "User-defined function"))
    for var_name in dict.fromkeys(_ASSIGN_RE.findall(code)):
        if var_name not in known and var_name not in seen:
            seen.add(var_name)
            items.append(CompletionItem(var_name, var_name, "var", "param/var", "脚本参数或变量"))
    return items


def _is_inside_params_block(lines: list[str], row: int) -> bool:
    """Check whether 0-indexed `row` is indented inside a top-level `params:` block."""
    if row <= 0 or row >= len(lines):
        return False
    cur_line = lines[row]
    if cur_line and cur_line[0] not in (" ", "\t"):
        return False
    for r in range(row - 1, -1, -1):
        raw = lines[r]
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if raw[0] not in (" ", "\t"):
            return stripped == "params:"
    return False


def _get_high_level_completions(
    code: str, lines: list[str], row: int, line_before: str, col: int, *, explicit: bool
) -> Optional[tuple[int, list[CompletionItem]]]:
    """Context-aware completions for high-level `.oas` clauses and blocks."""
    stripped = line_before.lstrip()
    if not stripped:
        return None

    # Zero-barrier Chinese DSL phrase completions
    zh_match = re.search(r"([\u4e00-\u9fff]+)$", line_before)
    if zh_match:
        zh_prefix = zh_match.group(1)
        zh_pool = [
            CompletionItem("最多跑 30分钟", "最多跑 30分钟", "keyword", "限制", "设置最长运行时间（也支持 2小时）"),
            CompletionItem("最多花 1000体力", "最多花 1000体力", "keyword", "限制", "设置最多消耗体力上限"),
            CompletionItem("至少留 300体力", "至少留 300体力", "keyword", "限制", "设置保底体力，低于此值自动停"),
            CompletionItem("到 23:30 就停", "到 23:30 就停", "keyword", "限制", "到指定时刻自动收尾停止"),
            CompletionItem("节奏 标准", "节奏 标准", "keyword", "节奏", "切换托管节奏：保守 / 标准 / 高强"),
            CompletionItem("循环：", "循环：", "keyword", "循环", "反复执行下方缩进的任务"),
            CompletionItem("突破券满了就：", "突破券满了就：", "keyword", "触发", "每当突破券满 30 张时自动插队执行"),
            CompletionItem("体力不足就：", "体力不足就：", "keyword", "触发", "体力触及保底线时改做零耗体任务"),
            CompletionItem("御魂满了就改用", "御魂满了就改用 默认/探索 刷困难探索，直到突破券满", "keyword", "兜底", "刷御魂满背包时的兜底动作"),
            CompletionItem("结束后：", "结束后：", "keyword", "收尾", "脚本结束前始终执行的收尾动作"),
            CompletionItem("用 默认/探索 刷 2章 困难探索", "用 默认/探索 刷 2章 困难探索", "task", "探索", "刷困难探索（必须写刷几章/几场或直到某条件）"),
            CompletionItem("用 默认/结界突破 清完结界突破", "用 默认/结界突破 清完结界突破", "task", "突破", "清光当前所有结界突破券"),
            CompletionItem("用 御魂/魂土 刷 15场 魂土", "用 御魂/魂土 刷 15场 魂土", "task", "御魂", "刷八岐大蛇·悲鸣（也支持 神罚 / 魂十）"),
            CompletionItem("用 御魂/业原火 刷 10场 业原火 痴之阵", "用 御魂/业原火 刷 10场 业原火 痴之阵", "task", "御魂", "刷业原火（不消耗体力）"),
            CompletionItem("用 默认/觉醒 刷 10场 火觉醒 拾层", "用 默认/觉醒 刷 10场 火觉醒 拾层", "task", "觉醒", "刷火/风/水/雷觉醒副本"),
            CompletionItem("刷 2章 困难探索", "刷 2章 困难探索", "task", "探索", "指定探索章数（也支持 10场 / 直到突破券满）"),
            CompletionItem("清完结界突破", "清完结界突破", "task", "突破", "打完所有突破券"),
            CompletionItem("直到突破券满", "直到突破券满", "keyword", "条件", "一直刷到突破券满 30 张"),
            CompletionItem("直到券空", "直到券空", "keyword", "条件", "一直打到突破券清零"),
            CompletionItem("开 经验100 金币100", "开 经验100 金币100", "keyword", "加成", "自动开启对应加成并在结束时关闭"),
            CompletionItem("只打 经验和掉落", "只打 经验和掉落", "keyword", "筛选", "探索时只打经验怪和掉落怪"),
            CompletionItem("回庭院", "回庭院", "func", "收尾", "自动返回庭院"),
            CompletionItem("关模拟器", "关模拟器", "func", "收尾", "结束后关闭模拟器"),
            CompletionItem("等待 5秒", "等待 5秒", "func", "辅助", "暂停等待指定时间"),
            CompletionItem("提示 完成", "提示 完成", "func", "辅助", "在运行日志里输出一条中文提示"),
        ]
        zh_hits = [it for it in zh_pool if zh_prefix in it.label]
        if zh_hits:
            return col - len(zh_prefix), zh_hits

    # Inside `params:` block after `=`
    if _is_inside_params_block(lines, row):
        eq_match = re.search(r"=\s*([A-Za-z0-9_\"']*)$", line_before)
        if eq_match:
            prefix = eq_match.group(1)
            if prefix or explicit:
                return col - len(prefix), _filter_items(list(_HL_PARAM_VALUE_COMPLETIONS), prefix)
        return None

    user_syms = _collect_user_symbols(code)

    # Active clause after `->` in inline `on <event> -> ...`
    arrow_idx = stripped.find("->")
    if stripped.startswith("on ") and arrow_idx >= 0:
        after_arrow = stripped[arrow_idx + 2 :].lstrip()
        if not after_arrow:
            if explicit or line_before.endswith("-> "):
                actions = [it for it in _HIGH_LEVEL_TOP_COMPLETIONS if it.kind in ("task", "func")]
                return col, actions
            return col, []
        # Delegate the part after `->` to normal high-level action completion
        sub_offset = len(line_before) - len(after_arrow)
        sub_res = _get_high_level_completions(
            code, lines, row, after_arrow, len(after_arrow), explicit=explicit
        )
        if sub_res is not None:
            return sub_offset + sub_res[0], sub_res[1]
        return None

    # `schedule <profile>` completion
    sched_match = re.match(r"^schedule\s+([A-Za-z0-9_]*)$", stripped)
    if sched_match:
        prefix = sched_match.group(1)
        sched_items = [
            CompletionItem("light", "light", "value", "保守", "保守托管：日活跃 4~6h，长草/风控敏感期"),
            CompletionItem("medium", "medium", "value", "标准", "标准托管：日活跃 7~9.5h，24h 无人值守"),
            CompletionItem("heavy", "heavy", "value", "高强", "高强托管：日活跃 10~13h，2~3 天后自动回落标准"),
        ]
        return col - len(prefix), _filter_items(sched_items, prefix)

    # `on <event>` completion
    on_match = re.match(r"^on\s+([A-Za-z0-9_]*)$", stripped)
    if on_match:
        prefix = on_match.group(1)
        return col - len(prefix), _filter_items(list(_HL_EVENT_COMPLETIONS), prefix)

    # Condition contexts: `stop when ...`, `whenever ...`, `repeat until/while ...`, `... until/while ...`
    cond_match = re.search(
        r"(?:^stop\s+when|^whenever|^repeat\s+(?:until|while)|\b(?:until|while))\s+(?:.*\s+)?([A-Za-z0-9_]*)$",
        stripped,
    )
    if cond_match:
        prefix = cond_match.group(1)
        if not prefix and not explicit and not line_before.endswith(" "):
            return None
        pool = list(_HL_CONDITION_COMPLETIONS) + [s for s in user_syms if s.kind == "var"]
        return col - len(prefix), _filter_items(pool, prefix)

    # `keep <value>` completion
    keep_match = re.match(r"^keep\s+([A-Za-z0-9_]*)$", stripped)
    if keep_match:
        prefix = keep_match.group(1)
        keep_pool = [
            CompletionItem("300 stamina", "300 stamina", "value", "保底", "保留 300 体力"),
            CompletionItem("500 stamina", "500 stamina", "value", "保底", "保留 500 体力"),
            *[s for s in user_syms if s.kind == "var"],
        ]
        return col - len(prefix), _filter_items(keep_pool, prefix)

    # Extract head action word when there is at least one space after it
    head_match = re.match(r"^(explore|raid|orochi|himiko|sea|sougenbi|awaken|awakening|secret|challenge|wanted|run)\s+(.*)$", stripped)
    if not head_match:
        return None
    head, rest = head_match.group(1), head_match.group(2)

    # Unit completion right after `for <N> `
    for_unit_match = re.search(r"\bfor\s+\S+\s+([A-Za-z]*)$", rest)
    if for_unit_match:
        prefix = for_unit_match.group(1)
        if head == "explore":
            units = [
                CompletionItem("chapters", "chapters", "unit", "章数", "探索章节轮数"),
                CompletionItem("battles", "battles", "unit", "场数", "探索战斗场数"),
            ]
        elif head == "raid":
            units = [
                CompletionItem("rounds", "rounds", "unit", "轮数", "结界突破页数（每页 9 人）"),
                CompletionItem("battles", "battles", "unit", "场数", "结界突破战斗场数"),
            ]
        else:
            units = [
                CompletionItem("battles", "battles", "unit", "场数", "御魂副本战斗场数"),
            ]
        return col - len(prefix), _filter_items(units, prefix)

    # Unit completion right after `leave <N> `
    if head == "raid":
        leave_unit = re.search(r"\bleave\s+\S+\s+([A-Za-z]*)$", rest)
        if leave_unit:
            prefix = leave_unit.group(1)
            return col - len(prefix), _filter_items(
                [CompletionItem("tickets", "tickets", "unit", "突破券", "保留的突破券数量")], prefix
            )

    # Inside `with "..."` or right after `with ` -> don't pop unrelated keywords
    if re.search(r"\bwith\s+(?:\"[^\"]*|'[^']*)$", rest) or re.search(r"\bwith\s+$", rest):
        return col, []

    # Token prefix being typed at the end of the action clause
    tok_match = re.search(r"([A-Za-z0-9_(\"']*)$", rest)
    prefix = tok_match.group(1) if tok_match else ""
    if not prefix and not explicit and not line_before.endswith(" "):
        return None

    if head == "explore":
        pool = list(_HL_EXPLORE_MODIFIERS)
    elif head == "raid":
        pool = list(_HL_RAID_MODIFIERS)
    elif head in _HL_SOUL_STAGE_COMPLETIONS:
        has_stage = bool(re.search(r'["\']', rest))
        pool = list(_HL_SOUL_MODIFIERS) if has_stage else list(_HL_SOUL_STAGE_COMPLETIONS[head]) + list(_HL_SOUL_MODIFIERS)
    elif head in ("awaken", "awakening"):
        pool = list(_HL_AWAKEN_MODIFIERS)
    elif head in ("secret", "challenge", "wanted"):
        pool = list(_HL_SIMPLE_BATTLE_MODIFIERS)
    elif head == "run":
        if not rest.strip() or (" " not in rest.strip() and not rest.endswith(" ")):
            pool = [s for s in user_syms if s.kind in ("task", "var")] + list(_HL_SOUL_MODIFIERS)
        else:
            pool = list(_HL_SOUL_MODIFIERS)
    else:
        return None

    return col - len(prefix), _filter_items(pool, prefix)


def _get_string_context(line_before: str) -> str:
    """Classify cursor context on a single line: 'code', 'comment', 'plain_string', or 'fstring_expr'."""
    in_quote: Optional[str] = None
    is_fstring = False
    brace_depth = 0
    in_format_spec = False
    i = 0
    n = len(line_before)
    while i < n:
        ch = line_before[i]
        if in_quote is None:
            if ch == "#":
                return "comment"
            if ch in ("'", '"'):
                in_quote = ch
                is_fstring = (
                    i > 0
                    and line_before[i - 1] in ("f", "F")
                    and (i == 1 or not (line_before[i - 2].isalnum() or line_before[i - 2] == "_"))
                )
                brace_depth = 0
                in_format_spec = False
            i += 1
            continue

        if ch == "\\" and brace_depth == 0:
            i += 2
            continue

        if not is_fstring:
            if ch == in_quote:
                in_quote = None
            i += 1
            continue

        if brace_depth == 0:
            if ch == in_quote:
                in_quote = None
                is_fstring = False
                i += 1
                continue
            if ch == "{":
                if i + 1 < n and line_before[i + 1] == "{":
                    i += 2
                    continue
                brace_depth = 1
                in_format_spec = False
                i += 1
                continue
            if ch == "}" and i + 1 < n and line_before[i + 1] == "}":
                i += 2
                continue
            i += 1
            continue

        if ch == "{":
            brace_depth += 1
            i += 1
            continue
        if ch == "}":
            brace_depth -= 1
            if brace_depth == 0:
                in_format_spec = False
            i += 1
            continue
        if ch == ":" and brace_depth == 1:
            in_format_spec = True
            i += 1
            continue
        if ch == in_quote:
            in_quote = None
            is_fstring = False
            brace_depth = 0
            in_format_spec = False
            i += 1
            continue
        i += 1

    if in_quote is None:
        return "code"
    if is_fstring and brace_depth > 0 and not in_format_spec:
        return "fstring_expr"
    return "plain_string"


def get_completions(
    code: str, row: int, col: int, *, explicit: bool = False
) -> tuple[int, list[CompletionItem]]:
    """Return `(replace_start_col, completion_items)` at 0-indexed `(row, col)`."""
    lines = code.splitlines()
    line = lines[row] if 0 <= row < len(lines) else ""
    col = max(0, min(col, len(line)))
    line_before = line[:col]

    str_ctx = _get_string_context(line_before)
    if str_ctx == "comment":
        return col, []

    preset_types = _infer_preset_types(code)

    # Inside `{...}` of an f-string: allow member access and state/user variable completions
    if str_ctx == "fstring_expr":
        member_match = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z0-9_]*)$", line_before)
        if member_match:
            obj_name, prefix = member_match.group(1), member_match.group(2)
            resolved_obj = preset_types.get(obj_name, obj_name)
            members = list(_MEMBER_COMPLETIONS.get(resolved_obj, ()))
            return col - len(prefix), _filter_items(members, prefix)
        ident_match = re.search(r"([A-Za-z_][A-Za-z0-9_]*)$", line_before)
        prefix = ident_match.group(1) if ident_match else ""
        if not prefix and not explicit:
            return col, []
        pool = list(_STATE_COMPLETIONS) + _collect_user_symbols(code)
        return col - len(prefix), _filter_items(pool, prefix)

    # Inside a plain string (or f-string literal text outside `{...}`):
    # suppress variable/keyword completions; only allow known enum values for `param='...'`
    if str_ctx == "plain_string":
        text_before = "\n".join(lines[:row] + [line_before])
        call_ctx = _find_enclosing_call(text_before)
        if call_ctx is not None:
            val_match = re.search(
                r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:\[[^\]]*,\s*|\[)?([A-Za-z0-9_'\"]*)$",
                line_before,
            )
            if val_match:
                param_name, raw_val = val_match.group(1), val_match.group(2)
                if param_name in _PARAM_VALUE_COMPLETIONS:
                    candidates = list(_PARAM_VALUE_COMPLETIONS[param_name])
                    start_col = col - len(raw_val)
                    if raw_val or explicit:
                        return start_col, _filter_items(candidates, raw_val)
                    return start_col, candidates
        return col, []

    # 1. Member access: `explore.` / `realm_raid.` / `equip_souls.` / `state.` / preset var
    member_match = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z0-9_]*)$", line_before)
    if member_match:
        obj_name, prefix = member_match.group(1), member_match.group(2)
        resolved_obj = preset_types.get(obj_name, obj_name)
        members = list(_MEMBER_COMPLETIONS.get(resolved_obj, ()))
        start_col = col - len(prefix)
        return start_col, _filter_items(members, prefix)

    text_before = "\n".join(lines[:row] + [line_before])
    call_ctx = _find_enclosing_call(text_before)

    # 2. Value completion right after `param=` (or inside `buffs=[...`)
    if call_ctx is not None:
        raw_callee, args_text = call_ctx
        callee = _resolve_callee(raw_callee, preset_types)
        val_match = re.search(
            r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:\[[^\]]*,\s*|\[)?([A-Za-z0-9_'\"]*)$",
            line_before,
        )
        if val_match:
            param_name, raw_val = val_match.group(1), val_match.group(2)
            if param_name in _PARAM_VALUE_COMPLETIONS:
                candidates = list(_PARAM_VALUE_COMPLETIONS[param_name])
                start_col = col - len(raw_val)
                if raw_val or explicit:
                    return start_col, _filter_items(candidates, raw_val)
                return start_col, candidates

        # 3. Inside call `(...)`: prioritize condition/state vars on first positional arg of run_when/run_until/run_while
        ident_match = re.search(r"([A-Za-z_][A-Za-z0-9_]*)$", line_before)
        prefix = ident_match.group(1) if ident_match else ""
        if not prefix and not explicit:
            return col, []
        used_params = set(re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*=", args_text))
        call_params = [
            p for p in _params_for_callee(callee) if p.label.rstrip("=") not in used_params
        ]
        logic_items = [
            it for it in _TOP_LEVEL_COMPLETIONS if it.label in ("and", "or", "not", "True", "False")
        ]
        user_syms = _collect_user_symbols(code)
        is_first_cond_arg = (
            (callee.endswith((".run_when", ".run_until", ".run_while")) or callee == "farm_cycle")
            and "," not in args_text
            and "=" not in args_text
        )
        if is_first_cond_arg:
            pool = list(_STATE_COMPLETIONS) + user_syms + logic_items + call_params
        else:
            pool = call_params + list(_STATE_COMPLETIONS) + user_syms + logic_items
        return col - len(prefix), _filter_items(pool, prefix)

    # 3.5. High-level `.oas` clause context completions
    hl_res = _get_high_level_completions(code, lines, row, line_before, col, explicit=explicit)
    if hl_res is not None:
        return hl_res

    # 4. General / top-level identifier completion
    ident_match = re.search(r"([A-Za-z_][A-Za-z0-9_]*)$", line_before)
    prefix = ident_match.group(1) if ident_match else ""
    if not prefix and not explicit:
        return col, []

    pool = list(_TOP_LEVEL_COMPLETIONS) + _collect_user_symbols(code)
    return col - len(prefix), _filter_items(pool, prefix)


def get_code_hint(code: str, row: int, col: int) -> str:
    """Return a concise live signature/parameter hint for the cursor position."""
    lines = code.splitlines()
    line = lines[row] if 0 <= row < len(lines) else ""
    col = max(0, min(col, len(line)))
    line_before = line[:col]
    text_before = "\n".join(lines[:row] + [line_before])
    preset_types = _infer_preset_types(code)

    # 1. Inside a call: check active keyword parameter first, then full call signature
    call_ctx = _find_enclosing_call(text_before)
    if call_ctx is not None:
        raw_callee, _ = call_ctx
        callee = _resolve_callee(raw_callee, preset_types)
        param_match = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*=[^,()]*$", line_before)
        if param_match and param_match.group(1) in _PARAM_HINTS:
            return f"提示: {_PARAM_HINTS[param_match.group(1)]}"
        if callee in _CALL_SIGNATURES:
            return f"签名: {_CALL_SIGNATURES[callee]}"

    # 2. On or right after a known symbol / dotted method
    dotted = re.search(r"([A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*)$", line_before)
    if dotted:
        resolved = _resolve_callee(dotted.group(1), preset_types)
        if resolved in _CALL_SIGNATURES:
            return f"签名: {_CALL_SIGNATURES[resolved]}"

    # 3. High-level `.oas` clause hint for current line
    stripped = line.lstrip()
    if stripped.startswith("stop when"):
        return _HL_CLAUSE_HINTS["stop when"]
    if stripped.startswith("return courtyard"):
        return _HL_CLAUSE_HINTS["return courtyard"]
    if stripped.startswith("shutdown emulator"):
        return _HL_CLAUSE_HINTS["shutdown emulator"]
    first_word_m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)", stripped)
    if first_word_m:
        fw = first_word_m.group(1)
        if fw in _HL_CLAUSE_HINTS and not stripped.startswith(f"{fw}."): 
            return _HL_CLAUSE_HINTS[fw]

    # 4. Find word under cursor
    left = col
    while left > 0 and (line[left - 1].isalnum() or line[left - 1] == "_"):
        left -= 1
    right = col
    while right < len(line) and (line[right].isalnum() or line[right] == "_"):
        right += 1
    word = line[left:right]
    if word in _SYMBOL_HINTS:
        return f"提示: {_SYMBOL_HINTS[word]}"
    if word in _PARAM_HINTS:
        return f"提示: {_PARAM_HINTS[word]}"

    return "提示: 输入自动补全 (Tab/Enter 确认, ↑↓ 选择, Ctrl+Space 触发, F1 帮助文档)"


SCRIPT_API_DOCS = """\
# 零基础中文脚本 3 分钟上手

不会编程、不认英文也没关系，直接像**给朋友写代肝便签**一样写中文就行，全程不用切英文输入法（中文逗号、冒号、引号或不加引号都能认）。

## 最简示例（5 行就能跑）

```text
最多跑 30分钟

循环：
    用 默认/探索 刷 1章 困难探索

结束后回庭院，关模拟器
```

## 只要记住 3 种句型

1. **定规矩（放最上面）**：`最多跑 2小时`、`最多花 1200体力`、`至少留 300体力`、`到 23:30 就停`、`节奏 标准`（可换成 `保守`/`高强`），多个停止条件可以用 `，或者` 连在一起。
2. **说干活（放在「循环：」下面并缩进）**：
   - **探索**：`用 默认/探索 刷 2章 困难探索`（可加 `开 经验100 金币100`、`只打 经验和掉落`，或者把 `2章` 换成 `直到突破券满`）
   - **结界突破**：`用 默认/结界突破 清完结界突破`（可加 `留 5张券`）
   - **御魂**：`用 御魂/魂土 刷 15场 魂土`（也支持 `神罚`、`魂十`、`业原火 痴之阵`、`日轮 日蚀`、`永生之海 肆层`）
   - **觉醒 / 秘闻 / 悬赏**：`刷 10场 火觉醒 拾层`、`刷 10场 秘闻`、`刷 悬赏`
3. **突发情况与收尾**：
   - `突破券满了就：` 下面缩进写要做的事（也可直接一行写 `突破券满了就用 默认/结界突破 清完结界突破`）
   - `体力不足就：` 体力低于保底线时改刷突破或业原火
   - `结束后：` 放 `回庭院`、`关模拟器`（也可一行写 `结束后回庭院，关模拟器`）

> 小技巧：点编辑器右上角「插入示例」可以直接选 **中文脚本示例** 改着玩；写错时红线会直接用中文告诉你哪一行怎么改。

---

# 进阶：英文高层 .oas 脚本语法手册

## 1. 参数与全局护栏（写在脚本顶部）

```text
params:
    budget   = 1200 stamina    # 体力预算（支持 stamina / battles / chapters / rounds / tickets）
    reserve  = 300 stamina     # 保底体力
    duration = 2h              # 时长字面量（支持 2h / 90m / 30s / 500ms）
    soul     = orochi "悲鸣"   # 御魂副本规格（orochi / himiko / sea / sougenbi）

schedule medium                # 可选：托管模式（light 保守 / medium 标准 / heavy 高强）
stop when elapsed >= duration or spent >= budget
keep reserve
```

- `schedule <light|medium|heavy>`：切换后台零配置托管模式（同步更新 TUI 与 24h 耗体速率预估；也支持 `保守`/`标准`/`高强`）。
- `stop when <条件>`：全局停止护栏，条件满足时在每个动作检查点自动收尾；顶层 `or` 分支中的体力上限（如 `spent >= budget`）还会自动换算剩余预算注入 `explore` 与非业原火 `soul_zone` 的 `max_stamina`。
- `keep <体力值>`：自动为所有耗体任务注入保底体力，并维护 `stamina_low` 状态。

## 2. 响应式守护（`whenever`）与循环（`repeat`）

```text
whenever tickets full:
    raid with "默认/结界突破" until tickets == 0

repeat:
    explore hard (exp, drop) with "默认/探索" for 2 chapters
    run soul with "御魂/魂土" for 15 battles
        on storage_full -> explore hard (exp, drop) with "默认/探索" until tickets full
```

- `whenever <条件>:`：每步动作前自动检查，条件满足即刻插队执行（如满 30 突破券自动清券）。
- `repeat:` / `repeat 5:` / `repeat until <条件>:` / `repeat while <条件>:`：循环执行，并在触发 `stop when` 或 `on stamina_low:` 时自动退出。

## 3. 核心玩法动作（自然短语）

- **探索副本**（必须显式写终止条件）：`explore [hard|normal] [(exp, drop)] [with "分组/阵容"] [bonus (exp100, coin100)] <for N chapters|battles | until/while 条件>`
  - Buff 支持 `(exp)`、`(coin)`、`(drop)` 或组合 `(exp, drop)`。
- **结界突破**：`raid [with "分组/阵容"] [bonus coin100] [attempts N] [leave N tickets] [for N rounds|battles | until/while 条件]`
  - `attempts N`：同一目标最多重试 N 次；`leave N tickets`：保留 N 张突破券。
- **御魂副本**：
  - `orochi "悲鸣"` / `orochi "神罚"` / `orochi "拾层"`（八岐大蛇）
  - `himiko "日蚀"` / `himiko "叁层"`（日轮之陨）
  - `sea "肆层"`（永生之海）
  - `sougenbi "痴之阵"`（业原火，不耗体力）
  - 均支持追加 `with "分组/阵容"`、`bonus soul` / `bonus (soul, coin100)`、`for N battles`、`until <条件>`、`while <条件>`。
- **觉醒副本**：`awaken [fire|wind|water|thunder] ["拾层"] [with "分组/阵容"] [bonus awakening] [for N battles | until/while 条件]`（也支持 `awakening` 别名及中文属性 `火`/`风`/`水`/`雷`）。
- **秘闻副本**：`secret ["层数"] [with "分组/阵容"] [for N battles]`。
- **式神挑战**：`challenge ["章节"] ["式神"] [with "分组/阵容"] [for N battles]`。
- **悬赏封印**：`wanted [with "分组/阵容"] [for N battles]`。
- **智能加成管理（`bonus`）**：支持 `awakening` / `soul` / `coin50` / `coin100` / `exp100` / `exp50`；支持弹窗内自动下滑查找，若所选加成当前账号未拥有或已过期会输出警告并继续运行，队列或脚本结束前自动关闭本次开启的所有加成。
- **自然条件表达**：支持 `tickets [is] full`、`tickets [is] empty`、`tickets [is] not empty`、`stamina [is] empty`、`stamina [is] not empty`、`stamina_low`。
- **切换御魂**：`equip "分组/阵容"`（已是该阵容时自动跳过）。
- **调用子任务/脚本**：`run <soul参数 | task名 | 脚本名> [with "分组/阵容"] [for N battles]`。

## 4. 事件处理、子任务与收尾

- **行内兜底**：在动作下方缩进一行 `on <事件> -> <动作>`（如 `on storage_full -> explore ...`）。
- **顶层事件**：`on stamina_low:` 体力触及 `keep` 保底线后自动转入低耗/零耗体收尾（如突破、业原火）。
- **复用子任务**：`task clear_tickets:` 定义子任务，正文中直接写 `clear_tickets` 或 `run clear_tickets`。
- **收尾块**：`finally:` 脚本结束前始终执行，常用 `log ...`、`return courtyard` 与 `shutdown`。
- **辅助指令**：`wait 3s`、`log f"耗体 {stamina_spent}"`、`stop "原因"`、`return courtyard`、`shutdown`（或 `shutdown emulator`，关闭模拟器）。

## 5. 常用实时状态与智能按需探测

- **体力、耗时与时钟**：`stamina`、`tickets`、`ticket_cap`、`tickets full`、`tickets empty`、`has_tickets`、`spent`（累计耗体）、`stamina_low`、`elapsed`（有效活跃秒数，自动扣除离线/休眠/暂停，可直接与 `2h`/`90m` 比较）、`wall_elapsed`（真实墙上总秒数，含离线与休眠）、时钟谓词 `after 23:30` / `before 08:00` / `between 23:00 and 07:00`（支持跨午夜）与 `clock >= 23:30`
- **多场景实时资源**（所有变量在当前场景不可见且尚未缓存时，解释器会自动跳转至对应场景单帧读取并缓存；未被引用的资源不会触发跳转）：
  - 探索地图：`challenge_tickets`（式神挑战券，同屏顺带读取 `stamina` 和 `tickets`）
  - 御魂·八岐大蛇：`orochi_scales`（紫蛇皮/御魂上限当前值）、`orochi_scales_cap`（通常 8000）、`golden_scales`（金蛇皮/大蛇的逆鳞）
  - 觉醒材料（按四麒麟分高/中/低三级）：`fire_high`/`fire_mid`/`fire_low`、`wind_high`/`wind_mid`/`wind_low`、`water_high`/`water_mid`/`water_low`、`thunder_high`/`thunder_mid`/`thunder_low`，以及最近一次觉醒页快捷属性 `awakening_high`/`awakening_mid`/`awakening_low`
  - 均支持 `<状态> is empty` / `<状态> is not empty` 自然表达，以及 `refresh [soul|fire|wind|water|thunder|challenge_tickets|all]` 主动刷新
- **战绩与日志**：`battles`、`wins`、`losses`、`win_rate`、`elapsed_minutes`、`stamina_spent`

## 6. 完整示例

```text
params:
    budget   = 1200 stamina
    reserve  = 300 stamina
    duration = 2h
    soul     = orochi "悲鸣"

stop when elapsed >= duration or spent >= budget
keep reserve

whenever tickets full:
    raid with "默认/结界突破" attempts 2 until tickets == 0

repeat:
    explore hard (exp, drop) with "默认/探索" for 2 chapters
    run soul with "御魂/魂土" for 15 battles
        on storage_full -> explore hard (exp, drop) with "默认/探索" until tickets full

on stamina_low:
    raid with "默认/结界突破" until tickets == 0
    sougenbi "痴之阵" with "御魂/业原火" for 10 battles

finally:
    log f"完成: {battles} 场, 耗体 {stamina_spent}, 耗时 {elapsed_minutes:.1f}m"
    return courtyard
```
"""
