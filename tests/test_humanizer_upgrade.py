"""宏观拟人节律（状态机/多尺度休整/作息/Session Bias/视觉反应/动态轮询/连击熔断）假时钟单元测试。"""

from __future__ import annotations

from datetime import datetime
import random
from typing import Any

import pytest

from onmyoji.humanizer import (
    AttentionState,
    CircuitBreakerTrippedError,
    ClickCircuitBreaker,
    DailyLimitReachedError,
    HumanBehaviorGuard,
    HumanizerConfig,
    SETTLEMENT_CLICK_POOL,
    perturb_independent_tasks,
    pick_settlement_click_zone,
)
from onmyoji.tasks.exploration import ExplorationConfig, ExplorationStats
from onmyoji.tui.runner import (
    ExecutionController,
    QueueExecutor,
    QueuedTask,
    RunState,
    TaskStatus,
    TaskType,
    _LiveBotProxy,
    _LiveControllerProxy,
)
from onmyoji.types.scene import Scene, SceneElement
from onmyoji.types.types import Point, Size


def test_attention_state_machine_and_lognormal_delays() -> None:
    clock = [0.0]
    guard = HumanBehaviorGuard(
        HumanizerConfig(
            enabled=True,
            focused_duration_minutes=(10.0, 10.0),
            distracted_duration_minutes=(15.0, 15.0),
            fatigued_duration_minutes=(12.0, 12.0),
            fatigue_onset_hours=1.0,
        ),
        time_fn=lambda: clock[0],
        rng=random.Random(7),
    )

    assert guard.attention_state is AttentionState.FOCUSED
    # 专注态采样倍率整体接近 0.85~1.05，偶发长尾
    focused_delays = [guard.scale_delay(1.0) for _ in range(200)]
    non_tail_focused = [d for d in focused_delays if d < 2.5]
    assert 0.85 <= sum(non_tail_focused) / len(non_tail_focused) <= 1.05

    # 推进虚拟时钟数小时，确认状态机能发生状态转移并出现 DISTRACTED / FATIGUED
    seen_states: set[AttentionState] = {guard.attention_state}
    for _ in range(30):
        clock[0] += 20.0 * 60.0
        seen_states.add(guard.attention_state)
    assert AttentionState.DISTRACTED in seen_states
    assert AttentionState.FATIGUED in seen_states

    # 强制切换到 DISTRACTED 检查倍率显著高于 FOCUSED 且存在 3~8s 长尾走神
    guard._set_attention_state(AttentionState.DISTRACTED, clock[0])
    distracted_delays = [guard.scale_delay(1.0) for _ in range(300)]
    tail_hits = [d for d in distracted_delays if d >= 3.0]
    non_tail_dist = [d for d in distracted_delays if d < 3.0]
    assert 1.30 <= sum(non_tail_dist) / len(non_tail_dist) <= 2.20
    assert len(tail_hits) >= 15


def test_multiscale_breaks_and_session_bias_refresh() -> None:
    clock = [0.0]
    slept: list[float] = []
    statuses: list[str] = []

    def fake_sleep(sec: float) -> None:
        slept.append(sec)
        clock[0] += sec

    guard = HumanBehaviorGuard(
        HumanizerConfig(
            enabled=True,
            micro_break_interval_minutes=(10.0, 10.0),
            micro_break_seconds=(12.0, 12.0),
            micro_break_use_exponential=False,
            work_block_minutes=(50.0, 50.0),
            long_break_seconds=(180.0, 180.0),
            deep_break_interval_minutes=(120.0, 120.0),
            deep_break_seconds=(900.0, 900.0),
            session_bias_refresh_minutes=(25.0, 25.0),
        ),
        time_fn=lambda: clock[0],
        rng=random.Random(99),
    )

    bias_initial = guard.session_bias
    assert -0.18 <= bias_initial[0] <= 0.18
    assert -0.18 <= bias_initial[1] <= 0.18

    # 26 分钟后 Session Bias 自动刷新
    clock[0] = 26.0 * 60.0
    bias_refreshed = guard.session_bias
    assert bias_refreshed != bias_initial

    # 推进至 51 分钟触发中休整（180s），并刷新 Session Bias & 恢复专注态
    guard._set_attention_state(AttentionState.DISTRACTED, clock[0])
    clock[0] = 51.0 * 60.0
    med = guard.maybe_take_break(fake_sleep, on_status=statuses.append, is_safe_point=True)
    assert med == 180.0
    assert guard.long_breaks_taken == 1
    assert guard.attention_state is AttentionState.FOCUSED
    assert guard.session_bias != bias_refreshed

    # 推进至 130 分钟触发深度休整（900s）
    clock[0] = 130.0 * 60.0
    deep = guard.maybe_take_break(fake_sleep, on_status=statuses.append, is_safe_point=True)
    assert deep == 900.0
    assert guard.deep_breaks_taken == 1
    assert any("拟人深度休整中" in s for s in statuses)


def test_daily_limit_and_quiet_hours_default_off_and_work_when_enabled() -> None:
    cfg_default = HumanizerConfig()
    assert cfg_default.daily_limit_enabled is False
    assert cfg_default.quiet_hours_enabled is False
    assert cfg_default.imperfect_habits_enabled is False
    assert cfg_default.circuit_breaker_consecutive_threshold == 8

    # 开启作息黑名单（02:00~08:00），当前 03:30 应休眠 4.5 小时
    clock = [0.0]
    wall = [datetime(2026, 12, 27, 3, 30, 0)]
    statuses: list[str] = []

    def fake_sleep(sec: float) -> None:
        clock[0] += sec

    guard_quiet = HumanBehaviorGuard(
        HumanizerConfig(
            quiet_hours_enabled=True,
            quiet_hours_start=2,
            quiet_hours_end=8,
        ),
        time_fn=lambda: clock[0],
        wall_clock_fn=lambda: wall[0],
        rng=random.Random(1),
    )
    assert guard_quiet.is_in_quiet_hours() is True
    assert guard_quiet.seconds_until_quiet_hours_end() == 4.5 * 3600.0
    slept = guard_quiet.maybe_take_break(
        fake_sleep, on_status=statuses.append, is_safe_point=True
    )
    assert slept == 4.5 * 3600.0
    assert any("作息休眠中" in s for s in statuses)

    # 开启每日上限（8 小时），超过后抛出 DailyLimitReachedError
    clock2 = [0.0]
    guard_limit = HumanBehaviorGuard(
        HumanizerConfig(
            daily_limit_enabled=True,
            daily_max_runtime_hours=(8.0, 8.0),
        ),
        time_fn=lambda: clock2[0],
        rng=random.Random(2),
    )
    clock2[0] = 8.1 * 3600.0
    with pytest.raises(DailyLimitReachedError):
        guard_limit.maybe_take_break(lambda _: None, is_safe_point=True)


def test_visual_reaction_delay_and_dynamic_polling_backoff() -> None:
    guard = HumanBehaviorGuard(
        HumanizerConfig(
            visual_reaction_enabled=True,
            visual_reaction_ms=(250, 500),
            dynamic_polling_enabled=True,
            dynamic_polling_range=(0.8, 1.5),
        ),
        rng=random.Random(11),
    )

    # 首次见到场景返回 250~500ms，停留在同一场景返回 0
    first = guard.consume_visual_reaction_delay(Scene.EXPLORATION_MAP)
    assert 0.25 <= first <= 0.50
    assert guard.consume_visual_reaction_delay(Scene.EXPLORATION_MAP) == 0.0
    second = guard.consume_visual_reaction_delay(Scene.BATTLE_RUNNING)
    assert 0.25 <= second <= 0.50

    # 战斗等待动态轮询退避在 0.8~1.5s 内并随等待次数逐步增大
    polls = [
        guard.next_poll_interval(0.3, is_waiting_scene=True)
        for _ in range(10)
    ]
    assert all(0.8 <= p <= 1.5 for p in polls)
    assert sum(polls[-3:]) / 3.0 > sum(polls[:3]) / 3.0


def test_settlement_pool_and_task_order_perturbation() -> None:
    # 结算点击池必须全部避开战斗失败按钮区 (x=340..1260, y=500..750)
    for center, size in SETTLEMENT_CLICK_POOL:
        x1, x2 = center.x - size.width // 2, center.x + size.width // 2
        y1, y2 = center.y - size.height // 2, center.y + size.height // 2
        assert not (not (x2 < 340 or x1 > 1260) and not (y2 < 500 or y1 > 750))
    zone = pick_settlement_click_zone(random.Random(5))
    assert zone in SETTLEMENT_CLICK_POOL

    items = ["A", "B", "C", "D"]
    assert perturb_independent_tasks(items, enabled=False) == items
    perturbed = perturb_independent_tasks(items, enabled=True, rng=random.Random(3))
    assert sorted(perturbed) == sorted(items)
    assert perturbed != items


def test_click_circuit_breaker_window_threshold_and_scene_reset() -> None:
    cb = ClickCircuitBreaker(
        enabled=True,
        window_size=15,
        consecutive_threshold=8,
        radius_px=30.0,
        max_recoveries=1,
    )
    cb.notify_scene_changed(Scene.EXPLORATION_STAGE)

    # 连续点击 7 次同一小区域不触发熔断
    for i in range(7):
        res = cb.record_click(target="BTN_FIGHT", x=500 + i % 3, y=300, timestamp=float(i))
        assert res.tripped is False
        assert res.consecutive_count == i + 1

    # 场景切换后计数清零
    assert cb.notify_scene_changed(Scene.BATTLE_RUNNING) is True
    assert cb.consecutive_count == 0

    # 无场景切换时连续点击第 8 次触发熔断
    for i in range(7):
        res = cb.record_click(target="BTN_FIGHT", x=500, y=300, timestamp=10.0 + i)
        assert res.tripped is False
    tripped = cb.record_click(target="BTN_FIGHT", x=502, y=299, timestamp=18.0)
    assert tripped.tripped is True
    assert tripped.consecutive_count == 8
    assert len(cb.window) == 15  # 滑动窗口最大保留 15 条

    # 允许 1 次通用恢复，之后耗尽
    assert cb.can_attempt_recovery() is True
    cb.mark_recovery_attempted()
    assert cb.can_attempt_recovery() is False


def test_proxy_applies_session_bias_strict_clamp_and_circuit_breaker_recovery_stop() -> None:
    clock = [0.0]
    guard = HumanBehaviorGuard(
        HumanizerConfig(
            session_bias_enabled=True,
            session_bias_range=(0.18, 0.18),
            visual_reaction_enabled=True,
            visual_reaction_ms=(300, 300),
            circuit_breaker_enabled=True,
            circuit_breaker_consecutive_threshold=4,
            circuit_breaker_max_recoveries=1,
        ),
        time_fn=lambda: clock[0],
        rng=random.Random(1),
    )

    clicks_seen: list[tuple[Point, Size]] = []
    close_calls = [0]

    class _FakeCtrl:
        def click(self, pt: Point, area: Size) -> Point:
            clicks_seen.append((pt, area))
            return pt

        def swipe(self, start: Point, end: Point, duration: float = 0.5) -> None:
            pass

        def close(self) -> None:
            close_calls[0] += 1

    class _FakeBot:
        def __init__(self) -> None:
            self.controller = _FakeCtrl()

        def detect_current_scene(self) -> tuple[Scene, Any]:
            return Scene.EXPLORATION_MAP, None

        def navigate_to(self, target: Scene) -> None:
            pass

        def click_scene_element(self, elem: SceneElement) -> Point:
            return self.controller.click(Point(500, 300), Size(height=40, width=100))

    # 1. 验证 _LiveControllerProxy 严格 Clamp Session Bias
    proxy_ctrl = _LiveControllerProxy(
        _FakeCtrl(),
        human_guard=guard,
        sleep_fn=lambda sec: clock.__setitem__(0, clock[0] + sec),
    )
    proxy_ctrl.click(Point(500, 300), Size(height=40, width=100))
    biased_pt, shrunk_size = clicks_seen[-1]
    assert biased_pt.x == 518  # 500 + 100 * 0.18
    assert biased_pt.y == 307  # 300 + round(40 * 0.18)
    # 收缩后范围完全落在原始 [450..550, 280..320] 内
    assert biased_pt.x - shrunk_size.width // 2 >= 450
    assert biased_pt.x + shrunk_size.width // 2 <= 550
    assert biased_pt.y - shrunk_size.height // 2 >= 280
    assert biased_pt.y + shrunk_size.height // 2 <= 320

    # 2. 验证 QueueExecutor 熔断流程：首次触发执行 1 次通用恢复，再次触发安全停止任务
    class _StuckRunner:
        def __init__(self, bot: Any, cfg: Any, **kwargs: Any) -> None:
            self.bot = bot
            self.stats = ExplorationStats()

        def run(self) -> ExplorationStats:
            # 模拟连续在同一位置空点（前 4 次触发恢复，再点 4 次安全中止）
            for _ in range(10):
                self.bot.controller.click(Point(500, 300), Size(height=40, width=100))
            return self.stats

    exec_ctrl = ExecutionController()
    executor = QueueExecutor(
        bot_factory=lambda: _FakeBot(),  # type: ignore[arg-type,return-value]
        controller=exec_ctrl,
        explore_runner_factory=_StuckRunner,
        human_guard=guard,
    )
    task = QueuedTask(task_type=TaskType.EXPLORATION, config=ExplorationConfig())
    snap = executor.run_queue([task])

    assert close_calls[0] == 1  # 执行过 1 次通用恢复（关闭/重连触控通道）
    assert task.status is TaskStatus.STOPPED
    assert snap.run_state is RunState.IDLE
    assert snap.last_stop_reason == "连击熔断停止"
    assert "熔断安全停止" in snap.progress_text
