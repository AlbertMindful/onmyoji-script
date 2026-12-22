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
    EquipSoulsConfig,
    EquipSoulsStats,
    EquipSoulsStopReason,
    ExplorationConfig,
    ExplorationStats,
    MonsterBuff,
    RealmRaidConfig,
    RealmRaidStats,
    RealmRaidStopReason,
    SoulZoneConfig,
    SoulZoneStats,
    SoulZoneStopReason,
    StopReason,
    normalize_soul_dungeon,
)
from onmyoji.types.types import Point

logger = get_logger("dsl")

DEFAULT_SCRIPTS_FILE = Path("configs") / "custom_scripts.json"
DEFAULT_SCRIPTS_DIR = Path("configs") / "scripts"
DEFAULT_BUILTIN_SCRIPTS_DIR = Path(__file__).resolve().parent / "builtin_scripts"
SCRIPT_FILE_SUFFIXES: tuple[str, ...] = (".oas", ".dsl")

DEFAULT_SCRIPT_TEMPLATE = """\
# Custom workflow — supports def/return, f-strings, task presets & farm_cycle()
# Tasks:   explore / realm_raid / soul_zone / equip_souls (.run / .run_when / .run_until / .run_while / .preset)
# High-level: farm_cycle(until, target_stamina=None, max_minutes=None, explore_team=None, raid_team=None, ...)
# Helpers: return_courtyard(), wait(seconds=1.0), log(*args), stop(reason="")
# State:   tickets, ticket_cap, tickets_full, tickets_empty, has_tickets,
#          stamina, stamina_spent, has_stamina, battles, wins, losses, win_rate,
#          elapsed_seconds, elapsed_minutes, elapsed_hours, stamina_per_hour,
#          current_team, current_group

exp_farm = explore.preset(difficulty="hard", buffs=["exp", "drop"])

while has_stamina or has_tickets:
    exp_farm.run_until(tickets_full or not has_stamina)
    realm_raid.run_until(tickets_empty)

log(f"Done: battles={battles}, stamina_spent={stamina_spent}, elapsed={elapsed_minutes:.1f}m")
return_courtyard()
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
    started_at: Optional[float] = None
    _clock: Callable[[], float] = field(
        default=time.monotonic, repr=False, compare=False
    )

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
    def elapsed_seconds(self) -> float:
        if self.started_at is None:
            return 0.0
        return max(0.0, float(self._clock() - self.started_at))

    @property
    def elapsed_minutes(self) -> float:
        return self.elapsed_seconds / 60.0

    @property
    def elapsed_hours(self) -> float:
        return self.elapsed_seconds / 3600.0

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
    ) -> None:
        self._executor = executor
        self._state = state
        self._checkpoint = checkpoint_fn
        self._defaults: dict[str, Any] = dict(defaults or {})

    def preset(self, **overrides: Any) -> _ExploreTaskAPI:
        """Create a reusable configured `explore` preset with bound default options."""
        _validate_option_keys(overrides, _EXPLORE_OPTION_KEYS, "explore.preset()")
        merged = {**self._defaults, **overrides}
        return _ExploreTaskAPI(
            self._executor, self._state, self._checkpoint, defaults=merged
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
        entry: Optional[tuple[int, int]] = (1450, 680),
        exit_no_target: bool = True,
        retries: int = 3,
        enter_timeout: float = 25.0,
        timeout: float = 25.0,
        expected_battle_duration: float = 8.0,
        preset_team: str = "",
    ) -> ExplorationConfig:
        parsed_difficulty = _parse_difficulty(difficulty)
        parsed_max_stamina = int(max_stamina) if max_stamina is not None else None
        parsed_buffs = _parse_buffs(buffs)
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
            preset_team=str(preset_team or "").strip(),
        )

    def run(self, **kwargs: Any) -> TaskRunResult:
        opts = self._merge(kwargs)
        cfg = self._build_config(**opts)
        stats = self._executor(cfg)
        reason = stats.stop_reason.value if stats.stop_reason else "completed"
        self._state.total_battles += stats.battles_completed
        self._state.stamina_consumed += stats.stamina_consumed
        self._state.last_stop_reason = reason
        if stats.last_stamina is not None:
            self._state.stamina = stats.last_stamina
        if stats.last_realm_tickets is not None:
            self._state.tickets, self._state.ticket_cap = stats.last_realm_tickets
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
        total = TaskRunResult(ran=False)
        for _ in range(max(1, int(max_iterations))):
            self._checkpoint()
            if bool(cond_fn()):
                break
            step = self.run(**opts)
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
    ) -> None:
        self._executor = executor
        self._state = state
        self._checkpoint = checkpoint_fn
        self._defaults: dict[str, Any] = dict(defaults or {})

    def preset(self, **overrides: Any) -> _RealmRaidTaskAPI:
        """Create a reusable configured `realm_raid` preset with bound default options."""
        _validate_option_keys(overrides, _REALM_OPTION_KEYS, "realm_raid.preset()")
        merged = {**self._defaults, **overrides}
        return _RealmRaidTaskAPI(
            self._executor, self._state, self._checkpoint, defaults=merged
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
    ) -> RealmRaidConfig:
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
        )

    def run(self, **kwargs: Any) -> TaskRunResult:
        opts = self._merge(kwargs)
        cfg = self._build_config(**opts)
        stats = self._executor(cfg)
        reason = stats.stop_reason.value if stats.stop_reason else "completed"
        self._state.total_battles += stats.battles_attempted
        self._state.total_wins += stats.battles_won
        self._state.total_losses += stats.battles_lost
        self._state.last_stop_reason = reason
        if stats.last_tickets is not None:
            self._state.tickets, self._state.ticket_cap = stats.last_tickets
        elif stats.stop_reason is RealmRaidStopReason.NO_TICKETS:
            self._state.tickets = 0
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
    ) -> None:
        self._executor = executor
        self._state = state
        self._checkpoint = checkpoint_fn
        self._defaults: dict[str, Any] = dict(defaults or {})

    def preset(self, **overrides: Any) -> _SoulZoneTaskAPI:
        """Create a reusable configured `soul_zone` preset with bound default options."""
        _validate_option_keys(overrides, _SOUL_ZONE_OPTION_KEYS, "soul_zone.preset()")
        merged = {**self._defaults, **overrides}
        return _SoulZoneTaskAPI(
            self._executor, self._state, self._checkpoint, defaults=merged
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
    ) -> SoulZoneConfig:
        try:
            parsed_dungeon = normalize_soul_dungeon(dungeon)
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
        )

    def run(self, **kwargs: Any) -> TaskRunResult:
        self._checkpoint()
        if self._executor is None:
            raise ScriptRuntimeError("soul_zone is not configured in this runtime")
        opts = self._merge(kwargs)
        cfg = self._build_config(**opts)
        stats = self._executor(cfg)
        reason = stats.stop_reason.value if stats.stop_reason else "completed"
        self._state.total_battles += stats.battles_completed
        self._state.total_losses += stats.battles_lost
        self._state.stamina_consumed += stats.stamina_consumed
        self._state.last_stop_reason = reason
        if stats.last_stamina is not None:
            self._state.stamina = stats.last_stamina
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
        total = TaskRunResult(ran=False)
        for _ in range(max(1, int(max_iterations))):
            self._checkpoint()
            if bool(cond_fn()):
                break
            step = self.run(**opts)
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

    if task_type in ("explore", "realm_raid", "soul_zone"):
        if task_type == "explore":
            opt_keys = _EXPLORE_OPTION_KEYS
        elif task_type == "realm_raid":
            opt_keys = _REALM_OPTION_KEYS
        else:
            opt_keys = _SOUL_ZONE_OPTION_KEYS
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
        run_equip_souls: Optional[Callable[[EquipSoulsConfig], EquipSoulsStats]] = None,
        return_courtyard: Optional[Callable[[], None]] = None,
        script_resolver: Optional[Callable[[str], Optional[str]]] = None,
        sleep_fn: Callable[[float], None] = lambda _: None,
        checkpoint_fn: Callable[[], None] = lambda: None,
        clock_fn: Callable[[], float] = time.monotonic,
        log_fn: Optional[Callable[[str], None]] = None,
        initial_state: Optional[ScriptState] = None,
        max_steps: int = 50000,
        max_call_depth: int = 32,
    ) -> None:
        self.state = initial_state or ScriptState(_clock=clock_fn)
        self.state._clock = clock_fn
        self._sleep = sleep_fn
        self._checkpoint = checkpoint_fn
        self._clock = clock_fn
        self._max_steps = max_steps
        self._max_call_depth = max_call_depth
        self._steps = 0
        self._script_depth = 0
        self._params_stack: list[dict[str, Any]] = [{}]
        self._script_resolver = script_resolver or _default_script_resolver
        self._frame_stack: list[dict[str, Any]] = []
        self._cond_stack: list[dict[str, ast.expr]] = []

        self._explore = _ExploreTaskAPI(run_exploration, self.state, checkpoint_fn)
        self._realm_raid = _RealmRaidTaskAPI(run_realm_raid, self.state, checkpoint_fn)
        self._soul_zone = _SoulZoneTaskAPI(run_soul_zone, self.state, checkpoint_fn)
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
            "tickets": lambda: self.state.tickets,
            "ticket_cap": lambda: self.state.ticket_cap,
            "tickets_full": lambda: self.state.tickets_full,
            "tickets_empty": lambda: self.state.tickets_empty,
            "has_tickets": lambda: self.state.has_tickets,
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
            "equip_souls": self._equip_souls,
            "state": self.state,
            # High-level workflow & helper actions
            "farm_cycle": self._farm_cycle,
            "param": _get_param,
            "params": {},
            "run_script": _run_named_script,
            "return_courtyard": _go_courtyard,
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

    def execute(
        self,
        code: str,
        *,
        params: Optional[dict[str, Any]] = None,
    ) -> ScriptState:
        tree = validate_script(code)
        self._steps = 0
        self._script_depth = 0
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
            # 2. Built-in live state getters
            if expr.id in self._live_getters:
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
            if isinstance(target_obj, (_ExploreTaskAPI, _RealmRaidTaskAPI, _SoulZoneTaskAPI)):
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
    config: ExplorationConfig | RealmRaidConfig | SoulZoneConfig | EquipSoulsConfig,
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
    CompletionItem("stop_on_full=", "stop_on_full=", "param", "True", "Stop when realm tickets reach cap"),
    CompletionItem("max_battles=", "max_battles=", "param", "0", "Max battles per call (0 = unlimited)"),
    CompletionItem("max_stamina=", "max_stamina=", "param", "None", "Max stamina to spend (None = unlimited)"),
    CompletionItem("min_stamina=", "min_stamina=", "param", "3", "Minimum stamina threshold to stop"),
    CompletionItem("repeat=", "repeat=", "param", "True", "Re-enter chapter automatically"),
    CompletionItem("entry=", "entry=", "param", "(1450, 680)", "Chapter entry coordinates (x, y)"),
)

_REALM_PARAMS: tuple[CompletionItem, ...] = (
    CompletionItem("rounds=", "rounds=", "param", "0 / 1", "Max 9-target pages (0 = drain all tickets)"),
    CompletionItem("max_attempts=", "max_attempts=", "param", "2", "Max retries on the same target before refresh"),
    CompletionItem("refresh_on_fail=", "refresh_on_fail=", "param", "True", "Refresh page when target hits max_attempts"),
    CompletionItem("auto_refresh=", "auto_refresh=", "param", "True", "Allow refreshing realm raid board"),
    CompletionItem("min_tickets=", "min_tickets=", "param", "1", "Minimum realm tickets to keep"),
    CompletionItem("max_battles=", "max_battles=", "param", "0", "Max battles per call (0 = unlimited)"),
    CompletionItem("preset_team=", "preset_team=", "param", "''", "Optional in-battle preset team: 'group/team' or 'team' (empty = no switch)"),
)

_SOUL_ZONE_PARAMS: tuple[CompletionItem, ...] = (
    CompletionItem("dungeon=", "dungeon=", "param", "'orochi'", "Dungeon: 'orochi'/八岐大蛇, 'sougenbi'/业原火, 'himiko'/日轮之陨, 'sea'/永生之海"),
    CompletionItem("stage=", "stage=", "param", "'悲鸣'", "Target stage (e.g. '悲鸣', '神罚', '拾层', '痴之阵', '日蚀', '肆层')"),
    CompletionItem("max_battles=", "max_battles=", "param", "1", "Max battles per call (0 = unlimited)"),
    CompletionItem("max_stamina=", "max_stamina=", "param", "None", "Max stamina to spend (None = unlimited)"),
    CompletionItem("min_stamina=", "min_stamina=", "param", "12", "Minimum stamina threshold to stop"),
    CompletionItem("preset_team=", "preset_team=", "param", "''", "Optional in-battle preset team: 'group/team' or 'team' (empty = no switch)"),
    CompletionItem("stop_on_storage_full=", "stop_on_storage_full=", "param", "True", "Stop when soul storage reaches cap"),
    CompletionItem("lock_team=", "lock_team=", "param", "True", "Ensure team lock icon is locked before challenge"),
    CompletionItem("auto_battle=", "auto_battle=", "param", "True", "Switch manual battle to auto"),
    CompletionItem("max_stage_scrolls=", "max_stage_scrolls=", "param", "5", "Max stage list swipes"),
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
        CompletionItem("stamina", "stamina", "state", "int | None", "Last observed stamina"),
        CompletionItem("stamina_consumed", "stamina_consumed", "state", "int", "Total stamina consumed"),
        CompletionItem("has_stamina", "has_stamina", "state", "bool", "True when stamina is sufficient"),
        CompletionItem("total_battles", "total_battles", "state", "int", "Total battles fought"),
        CompletionItem("total_wins", "total_wins", "state", "int", "Total battles won"),
        CompletionItem("total_losses", "total_losses", "state", "int", "Total battles lost"),
        CompletionItem("win_rate", "win_rate", "state", "float", "Realm raid win rate percentage"),
        CompletionItem("elapsed_seconds", "elapsed_seconds", "state", "float", "Elapsed script runtime in seconds"),
        CompletionItem("elapsed_minutes", "elapsed_minutes", "state", "float", "Elapsed script runtime in minutes"),
        CompletionItem("elapsed_hours", "elapsed_hours", "state", "float", "Elapsed script runtime in hours"),
        CompletionItem("stamina_per_hour", "stamina_per_hour", "state", "float", "Current stamina consumption rate / hour"),
        CompletionItem("current_team", "current_team", "state", "str", "Last equipped preset team name"),
        CompletionItem("current_group", "current_group", "state", "str", "Last equipped preset group name"),
        CompletionItem("last_stop_reason", "last_stop_reason", "state", "str", "Last task stop reason"),
    ),
}

_STATE_COMPLETIONS: tuple[CompletionItem, ...] = (
    CompletionItem("tickets", "tickets", "state", "int | None", "Current realm tickets"),
    CompletionItem("ticket_cap", "ticket_cap", "state", "int", "Realm ticket cap (usually 30)"),
    CompletionItem("tickets_full", "tickets_full", "state", "bool", "True when realm tickets are full"),
    CompletionItem("tickets_empty", "tickets_empty", "state", "bool", "True when realm tickets are 0"),
    CompletionItem("has_tickets", "has_tickets", "state", "bool", "True when realm tickets > 0"),
    CompletionItem("stamina", "stamina", "state", "int | None", "Current stamina"),
    CompletionItem("stamina_spent", "stamina_spent", "state", "int", "Total stamina consumed"),
    CompletionItem("has_stamina", "has_stamina", "state", "bool", "True when stamina is sufficient"),
    CompletionItem("battles", "battles", "state", "int", "Total battles fought"),
    CompletionItem("wins", "wins", "state", "int", "Total wins"),
    CompletionItem("losses", "losses", "state", "int", "Total losses"),
    CompletionItem("win_rate", "win_rate", "state", "float", "Win rate percentage (0-100)"),
    CompletionItem("elapsed_seconds", "elapsed_seconds", "state", "float", "Seconds since script start"),
    CompletionItem("elapsed_minutes", "elapsed_minutes", "state", "float", "Minutes since script start"),
    CompletionItem("elapsed_hours", "elapsed_hours", "state", "float", "Hours since script start"),
    CompletionItem("stamina_per_hour", "stamina_per_hour", "state", "float", "Stamina spent per hour"),
    CompletionItem("current_team", "current_team", "state", "str", "Last equipped preset team"),
    CompletionItem("current_group", "current_group", "state", "str", "Last equipped preset group"),
    CompletionItem("last_stop_reason", "last_stop_reason", "state", "str", "Last stop reason"),
)

_TOP_LEVEL_COMPLETIONS: tuple[CompletionItem, ...] = (
    CompletionItem("explore", "explore", "task", "task", "Exploration task (.run / .run_when / .run_until / .run_while / .preset)"),
    CompletionItem("realm_raid", "realm_raid", "task", "task", "Realm Raid task (.run / .run_when / .run_until / .run_while / .preset)"),
    CompletionItem("soul_zone", "soul_zone", "task", "task", "Soul Zone task (.run / .run_when / .run_until / .run_while / .preset)"),
    CompletionItem("equip_souls", "equip_souls", "task", "task", "Equip preset souls (.run / .use / .ensure / .run_when / .preset)"),
    CompletionItem("farm_cycle", "farm_cycle(", "func", "(until, target_stamina=..., explore_team=..., raid_team=...)", "Explore <-> Realm Raid loop with auto soul switching"),
    CompletionItem("param", "param(", "func", "(name, default=None)", "Read an input parameter with a default value"),
    CompletionItem("params", "params", "state", "dict", "Dictionary of input parameters passed to the script"),
    CompletionItem("run_script", "run_script(", "func", "(name, **params)", "Run a built-in or user DSL script with optional params"),
    CompletionItem("stop when", "stop when ", "keyword", "guard", "High-level global stop condition (e.g. stop when elapsed >= 2h)"),
    CompletionItem("keep", "keep ", "keyword", "guard", "High-level global stamina reserve (e.g. keep 300 stamina)"),
    CompletionItem("whenever", "whenever ", "keyword", "guard", "High-level reactive guard (e.g. whenever tickets full:)"),
    CompletionItem("repeat", "repeat:", "keyword", "loop", "High-level repeat loop block"),
    CompletionItem("raid", "raid ", "task", "action", "High-level realm raid action (raid with '...' until tickets == 0)"),
    CompletionItem("orochi", "orochi ", "task", "action", "High-level Orochi soul zone (orochi '悲鸣' for 15 battles)"),
    CompletionItem("himiko", "himiko ", "task", "action", "High-level Himiko soul zone (himiko '三层' for 15 battles)"),
    CompletionItem("sea", "sea ", "task", "action", "High-level Sea of Eternity (sea '四层' for 15 battles)"),
    CompletionItem("sougenbi", "sougenbi ", "task", "action", "High-level Sougenbi (sougenbi '痴' for 10 battles)"),
    CompletionItem("finally", "finally:", "keyword", "block", "High-level cleanup block executed at script end"),
    *_STATE_COMPLETIONS,
    CompletionItem("state", "state", "state", "object", "Live state object"),
    CompletionItem("return_courtyard", "return_courtyard()", "func", "()", "Navigate back to Courtyard"),
    CompletionItem("wait", "wait(", "func", "(seconds=1.0)", "Sleep for N seconds (default 1.0)"),
    CompletionItem("log", "log(", "func", "(*args)", "Write message or status summary to logs"),
    CompletionItem("stop", "stop(", "func", "(reason='')", "Cleanly stop script execution early"),
    CompletionItem("def", "def ", "keyword", "func", "Define reusable workflow function"),
    CompletionItem("return", "return ", "keyword", "control", "Return value from function"),
    CompletionItem("while", "while ", "keyword", "loop", "Loop while condition is True"),
    CompletionItem("for", "for ", "keyword", "loop", "Iterate over sequence or range(...)"),
    CompletionItem("range", "range(", "func", "(n)", "Generate integer sequence"),
    CompletionItem("enumerate", "enumerate(", "func", "(seq)", "Iterate with (index, item) pairs"),
    CompletionItem("zip", "zip(", "func", "(a, b)", "Iterate paired sequences"),
    CompletionItem("round", "round(", "func", "(x, n)", "Round numeric value"),
    CompletionItem("if", "if ", "keyword", "branch", "Conditional branch"),
    CompletionItem("elif", "elif ", "keyword", "branch", "Else-if branch"),
    CompletionItem("else", "else:", "keyword", "branch", "Fallback branch"),
    CompletionItem("and", "and ", "keyword", "logic", "Logical AND"),
    CompletionItem("or", "or ", "keyword", "logic", "Logical OR"),
    CompletionItem("not", "not ", "keyword", "logic", "Logical NOT"),
    CompletionItem("break", "break", "keyword", "control", "Exit current loop"),
    CompletionItem("continue", "continue", "keyword", "control", "Next loop iteration"),
    CompletionItem("True", "True", "value", "bool", "Boolean True"),
    CompletionItem("False", "False", "value", "bool", "Boolean False"),
)

_CALL_SIGNATURES: dict[str, str] = {
    "explore.run": "explore.run(difficulty='hard', chapters=1, buffs=None, preset_team='', stop_on_full=True, max_stamina=None)",
    "explore.run_when": "explore.run_when(cond, difficulty='hard', chapters=1, buffs=None, preset_team='')  # default: not tickets_full and has_stamina",
    "explore.run_until": "explore.run_until(cond, difficulty='hard', chapters=1, buffs=None, preset_team='')  # default: tickets_full or not has_stamina",
    "explore.run_while": "explore.run_while(cond, difficulty='hard', chapters=1, buffs=None, preset_team='')  # default: has_stamina and not tickets_full",
    "explore.preset": "explore.preset(difficulty='hard', chapters=1, buffs=None, preset_team='', ...) -> reusable explore preset",
    "realm_raid.run": "realm_raid.run(rounds=0, max_attempts=2, refresh_on_fail=True, auto_refresh=True, min_tickets=1, preset_team='')",
    "realm_raid.run_when": "realm_raid.run_when(cond, rounds=0, max_attempts=2, refresh_on_fail=True, preset_team='')  # default: has_tickets",
    "realm_raid.run_until": "realm_raid.run_until(cond, rounds=1/step, max_attempts=2, refresh_on_fail=True, preset_team='')  # default: tickets_empty",
    "realm_raid.run_while": "realm_raid.run_while(cond, rounds=1/step, max_attempts=2, refresh_on_fail=True, preset_team='')  # default: has_tickets",
    "realm_raid.preset": "realm_raid.preset(rounds=0, max_attempts=2, refresh_on_fail=True, preset_team='', ...) -> reusable realm_raid preset",
    "soul_zone.run": "soul_zone.run(dungeon='orochi', stage='悲鸣', max_battles=1, max_stamina=None, preset_team='', stop_on_storage_full=True, lock_team=True)",
    "soul_zone.run_when": "soul_zone.run_when(cond, dungeon='orochi', stage='悲鸣', ...)  # default: has_stamina",
    "soul_zone.run_until": "soul_zone.run_until(cond, dungeon='orochi', stage='悲鸣', ...)  # default: not has_stamina",
    "soul_zone.run_while": "soul_zone.run_while(cond, dungeon='orochi', stage='悲鸣', ...)  # default: has_stamina",
    "soul_zone.preset": "soul_zone.preset(dungeon='orochi', stage='悲鸣', ...) -> reusable soul_zone preset",
    "equip_souls.run": "equip_souls.run(team, group='', return_after=True, skip_if_same=False)",
    "equip_souls.use": "equip_souls.use(team, group='', return_after=True) — Equip preset soul team",
    "equip_souls.ensure": "equip_souls.ensure(team, group='', return_after=True) — Equip only if not already active",
    "equip_souls.run_when": "equip_souls.run_when(cond, team, group='', return_after=True)",
    "equip_souls.preset": "equip_souls.preset(team=..., group='', return_after=True) -> reusable equip_souls preset",
    "farm_cycle": "farm_cycle(until, target_stamina=None, max_minutes=None, max_cycles=0, explore_team=None, raid_team=None, buffs=None)",
    "param": "param(name, default=None) -> value of input parameter or default",
    "run_script": "run_script(name, **params) -> run another built-in or user .oas script",
    "wait": "wait(seconds=1.0) — Pause execution for N seconds",
    "log": "log(*args) — Log custom text, or current status summary when empty",
    "stop": "stop(reason='') — Cleanly stop script execution early",
    "return_courtyard": "return_courtyard() — Navigate back to Courtyard",
    "range": "range(stop) or range(start, stop)",
}

_PARAM_HINTS: dict[str, str] = {
    item.label.rstrip("="): f"{item.label}{item.detail} — {item.doc}"
    for item in (
        *_EXPLORE_PARAMS,
        *_REALM_PARAMS,
        *_SOUL_ZONE_PARAMS,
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
_PRESET_RE = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(explore|realm_raid|soul_zone|equip_souls)\.preset\s*\(",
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
    known = {it.label for it in _TOP_LEVEL_COMPLETIONS}
    items: list[CompletionItem] = []
    seen: set[str] = set()
    for fn_name in dict.fromkeys(_DEF_RE.findall(code)):
        if fn_name not in known and fn_name not in seen:
            seen.add(fn_name)
            items.append(CompletionItem(fn_name, f"{fn_name}(", "func", "def", "User-defined function"))
    for var_name in dict.fromkeys(_ASSIGN_RE.findall(code)):
        if var_name not in known and var_name not in seen:
            seen.add(var_name)
            items.append(CompletionItem(var_name, var_name, "var", "local", "Script variable / named condition"))
    return items


def get_completions(
    code: str, row: int, col: int, *, explicit: bool = False
) -> tuple[int, list[CompletionItem]]:
    """Return `(replace_start_col, completion_items)` at 0-indexed `(row, col)`."""
    lines = code.splitlines()
    line = lines[row] if 0 <= row < len(lines) else ""
    col = max(0, min(col, len(line)))
    line_before = line[:col]

    # Ignore comments
    if "#" in line_before:
        return col, []

    preset_types = _infer_preset_types(code)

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

    # Find word under cursor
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
# Custom Script API Reference

## 1. 任务对象与可复用预设 (`.preset()`)

所有任务对象都支持 `.preset(**defaults)`，把常用参数封装成可复用配置：
```python
exp_farm = explore.preset(difficulty="hard", buffs=["exp", "drop"])
raid_fast = realm_raid.preset(max_attempts=2, refresh_on_fail=True)
```

### `explore`（探索副本）
- `explore.run(difficulty="hard", chapters=1, buffs=None, buff_mode="any", preset_team="", stop_on_full=True, max_battles=0, max_stamina=None, min_stamina=3, repeat=True, entry=(1450, 680))`
  - `preset_team` 可选，格式为 `"分组/阵容"` 或 `"阵容"`（留空则不切换）
- `explore.run_when(cond, ...)`：条件为真时执行（默认 `not tickets_full and has_stamina`）
- `explore.run_until(cond, ..., max_iterations=200)`：循环直到条件为真（默认 `tickets_full or not has_stamina`）
- `explore.run_while(cond, ..., max_iterations=200)`：条件为真时持续循环（默认 `has_stamina and not tickets_full`）
- `explore.preset(...)`：返回绑定默认参数的探索对象

### `realm_raid`（结界突破）
- `realm_raid.run(rounds=0, max_battles=0, max_attempts=2, refresh_on_fail=True, auto_refresh=True, min_tickets=1, preset_team="")`
- `realm_raid.run_when(cond, ...)`：默认 `has_tickets`
- `realm_raid.run_until(cond, rounds=1/step, ..., max_iterations=200)`：默认 `tickets_empty`
- `realm_raid.run_while(cond, rounds=1/step, ..., max_iterations=200)`：默认 `has_tickets`
- `realm_raid.preset(...)`：返回绑定默认参数的结界突破对象

### `soul_zone`（御魂副本）
- `soul_zone.run(dungeon="orochi", stage="悲鸣", max_battles=1, max_stamina=None, min_stamina=12, preset_team="", stop_on_storage_full=True, lock_team=True, auto_battle=True)`
  - `dungeon` 支持 `"orochi"`(八岐大蛇) / `"sougenbi"`(业原火) / `"himiko"`(日轮之陨) / `"sea"`(永生之海)
- `soul_zone.run_when(cond, ...)`：默认 `has_stamina`
- `soul_zone.run_until(cond, ..., max_iterations=200)`：默认 `not has_stamina`
- `soul_zone.run_while(cond, ..., max_iterations=200)`：默认 `has_stamina`
- `soul_zone.preset(...)`：返回绑定默认参数的御魂副本对象

### `equip_souls`（装备御魂预设）
- `equip_souls.run(team, group="", return_after=True, skip_if_same=False)`
- `equip_souls.use(team, group="")`：`.run()` 的简写别名
- `equip_souls.ensure(team, group="")`：仅在当前阵容不同时切换（适合放在循环中）
- `equip_souls.run_when(cond, team, group="")`：条件为真时切换御魂
- `equip_souls.preset(team=..., group=...)`：返回绑定默认阵容的对象

## 2. 高层抽象：`farm_cycle(...)`（探索 ↔ 结界突破自动循环）
一句话表达最常见的「满券突破 + 自动换御魂 + 定时/定体力停止」循环：
```python
farm_cycle(
    target_stamina=1000,
    max_minutes=120,
    buffs=["exp", "drop"],
    explore_team="困28狗粮",
    raid_team="结界突破",
)
```
也支持传入动态停止条件：`farm_cycle(elapsed_hours >= 2 or stamina_spent >= 1000, buffs=["exp"])`

## 3. 实时状态变量与命名条件（自动动态求值）
- 突破券：`tickets` / `ticket_cap` / `tickets_full` / `tickets_empty` / `has_tickets`
- 体力：`stamina` / `stamina_spent` / `has_stamina`
- 战绩：`battles` / `wins` / `losses` / `win_rate`（胜率百分比）
- 时长与效率：`elapsed_seconds` / `elapsed_minutes` / `elapsed_hours` / `stamina_per_hour`
- 当前预设御魂：`current_team` / `current_group` / `last_stop_reason`
- 命名条件每轮自动重新求值：
  `stop_explore = tickets_full or stamina_spent >= 300`

## 4. 语言表达能力与辅助函数
- **自定义函数**：`def run_phase(team, chapters=2): ...` 与 `return`
- **f-string 格式化**：`log(f"耗时 {elapsed_minutes:.1f}m，已耗体力 {stamina_spent}")`
- **切片与解包**：`a, b = pair`、`for idx, team in enumerate(teams):`、`items[:3]`
- **辅助函数**：`return_courtyard()`、`wait(seconds=1.0)`、`log(*args)`、`stop(reason="")`
- **内置函数**：`range`、`len`、`min`、`max`、`abs`、`round`、`sum`、`any`、`all`、`enumerate`、`zip`、`sorted`
- **控制流与运算符**：`while`、`for`、`if/elif/else`、`break`、`continue`、`and/or/not`、`+ - * / // %`

## 5. 示例：自定义函数 + 预设 + 定时日志
```python
exp_farm = explore.preset(difficulty="hard", buffs=["exp", "drop"])

def switch_and_raid(team="结界突破"):
    if not has_tickets:
        return
    equip_souls.ensure(team)
    realm_raid.run_until(tickets_empty)

while has_stamina and elapsed_minutes < 90:
    equip_souls.ensure("困28狗粮")
    exp_farm.run_while(has_stamina and not tickets_full)
    switch_and_raid()
    log(f"进度: 体力-{stamina_spent}, 速率 {stamina_per_hour:.0f}/h")

return_courtyard()
```
"""
