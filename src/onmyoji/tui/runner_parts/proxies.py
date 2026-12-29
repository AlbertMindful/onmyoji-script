"""Live bot/controller proxies, navigation guard, and workload helpers."""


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
from onmyoji.tui.runner_parts import models as _models
from onmyoji.tui.runner_parts.models import *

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


