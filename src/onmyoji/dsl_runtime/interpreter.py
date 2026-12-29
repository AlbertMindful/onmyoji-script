"""Safe tree-walking interpreter for custom Onmyoji automation scripts."""

from __future__ import annotations

import ast
from datetime import datetime
import re
import time
from typing import Any, Callable, Optional

from onmyoji.tasks import (
    AwakeningZoneConfig,
    AwakeningZoneStats,
    EquipSoulsConfig,
    EquipSoulsStats,
    ExplorationConfig,
    ExplorationStats,
    RealmRaidConfig,
    RealmRaidStats,
    SecretZoneConfig,
    SecretZoneStats,
    ShikigamiChallengeConfig,
    ShikigamiChallengeStats,
    SoulZoneConfig,
    SoulZoneStats,
    WantedQuestsConfig,
    WantedQuestsStats,
    resolve_probe_group,
)
from onmyoji.dsl_runtime.state import (
    ScriptRuntimeError,
    ScriptState,
    ScriptSyntaxError,
    TaskRunResult,
    _BreakSignal,
    _ContinueSignal,
    _ReturnSignal,
    _StopSignal,
    logger,
)
from onmyoji.dsl_runtime.task_apis import (
    _AwakeningZoneTaskAPI,
    _EquipSoulsTaskAPI,
    _ExploreTaskAPI,
    _RealmRaidTaskAPI,
    _SecretZoneTaskAPI,
    _ShikigamiChallengeTaskAPI,
    _SoulZoneTaskAPI,
    _UserFunction,
    _WantedQuestsTaskAPI,
)
from onmyoji.dsl_runtime.store import _default_script_resolver
from onmyoji.dsl_runtime.validator import validate_script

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

