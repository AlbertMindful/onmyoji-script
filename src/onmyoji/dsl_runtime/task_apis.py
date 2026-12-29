"""Script-facing task API wrappers (explore, raid, soul_zone, awaken, secret, challenge, wanted, equip)."""

from __future__ import annotations

import ast
from typing import Any, Callable, Optional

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
)
from onmyoji.types.types import Point
from onmyoji.dsl_runtime.state import (
    ScriptRuntimeError,
    ScriptState,
    TaskRunResult,
    _AWAKENING_ZONE_OPTION_KEYS,
    _AWAKENING_ZONE_TERMINAL_REASONS,
    _EQUIP_SOULS_OPTION_KEYS,
    _EXPLORE_OPTION_KEYS,
    _EXPLORE_TERMINAL_REASONS,
    _FARM_CYCLE_OPTION_KEYS,
    _REALM_OPTION_KEYS,
    _REALM_TERMINAL_REASONS,
    _ReturnSignal,
    _SECRET_ZONE_OPTION_KEYS,
    _SHIKIGAMI_CHALLENGE_OPTION_KEYS,
    _SOUL_ZONE_OPTION_KEYS,
    _SOUL_ZONE_TERMINAL_REASONS,
    _WANTED_QUESTS_OPTION_KEYS,
    _parse_buffs,
    _parse_difficulty,
    _validate_option_keys,
    logger,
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
