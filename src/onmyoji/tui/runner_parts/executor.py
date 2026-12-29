"""QueueExecutor orchestration engine."""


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
from onmyoji.tui.runner_parts.models import *
from onmyoji.tui.runner_parts.models import (_detect_workload_overhead_flags)  # noqa: F401

from onmyoji.tui.runner_parts.proxies import *
from onmyoji.tui.runner_parts.proxies import (_LiveBotProxy, _navigate_with_control, _supports_kwarg)  # noqa: F401

from onmyoji.tui.runner_parts.proxies import (
    _LiveBotProxy,
    _LiveControllerProxy,
    _navigate_with_control,
    _supports_kwarg,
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

                active_profile = self._schedule_manager.profile
                woke_early_by_profile_change = False
                remaining = max(0.0, float(decision.duration_seconds))
                while remaining > 0.0:
                    step = min(0.5, remaining)
                    self.controller.sleep(step)
                    remaining -= step
                    current_profile = self._schedule_manager.profile
                    if current_profile is not active_profile:
                        active_profile = current_profile
                        new_decision = self._schedule_manager.evaluate_rest()
                        if not new_decision.should_rest:
                            logger.info(
                                "[自动托管] 托管模式已切换为「%s」，当前时段无需休整，立即唤醒恢复运行",
                                current_profile.label,
                            )
                            woke_early_by_profile_change = True
                            break
                        decision = new_decision
                        remaining = max(0.0, float(new_decision.duration_seconds))
                        snapshot.current_scene = (
                            "夜间休眠" if decision.kind == "nightly_sleep" else "已离线"
                        )
                        snapshot.progress_text = decision.quiet_status
                        _sync_schedule_snapshot()
                        self._emit_snapshot(snapshot)

                snapshot.progress_text = "正在重新启动游戏..."
                self._emit_snapshot(snapshot)
                try:
                    try:
                        self._launch_game_app_fn(device, stopped_pkg)
                    except TypeError:
                        self._launch_game_app_fn(device)
                except Exception as exc:
                    logger.warning("[自动托管] 拉起游戏进程失败: %s", exc)

                if woke_early_by_profile_change:
                    self._schedule_manager.reset_active_clock()
                else:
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
            if _supports_kwarg(self._bot_factory, "sleep_fn"):
                raw_bot = self._bot_factory(sleep_fn=self.controller.sleep)
            else:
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


