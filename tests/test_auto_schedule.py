"""零配置全自动托管节律（AutoScheduleManager）、游戏进程上下线、DSL/TUI 联动与 24h 耗体 ETA 假时钟单元测试。"""

from __future__ import annotations

from dataclasses import replace as dc_replace
from datetime import datetime, timedelta
from pathlib import Path
import random
from typing import Any
from unittest.mock import MagicMock

import numpy as np
import pytest

from onmyoji.device import detect_game_package, launch_game_app, stop_game_app
from onmyoji.dsl import ScriptInterpreter, ScriptRuntimeError, ScriptState
from onmyoji.dsl_frontend import HighLevelSyntaxError, compile_high_level_dsl
from onmyoji.humanizer import AttentionState, HumanBehaviorGuard, HumanizerConfig
from onmyoji.scheduler import (
    AutoScheduleManager,
    DEFAULT_PROFILE_SPECS,
    ScheduleProfile,
    format_quiet_offline_status,
    normalize_schedule_profile,
)
from onmyoji.tasks import ExplorationStats
from onmyoji.tui.queue_store import QueueStore
from onmyoji.tui.runner import (
    CustomScriptConfig,
    ExecutionController,
    QueuedTask,
    QueueExecutor,
    TaskType,
    format_stamina_eta,
)
from onmyoji.types.scene import Scene


class FakeClock:
    def __init__(self, start_dt: datetime, start_mono: float = 1000.0) -> None:
        self.dt = start_dt
        self.mono = start_mono

    def wall(self) -> datetime:
        return self.dt

    def monotonic(self) -> float:
        return self.mono

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.dt += timedelta(seconds=seconds)


# ---------------------------------------------------------------------------
# 1. 三档预设预算 / 分段 / 离线窗口 / 夜间睡眠范围
# ---------------------------------------------------------------------------
def test_profile_budget_and_window_ranges(tmp_path: Path) -> None:
    for profile, expected_budget_max in [
        (ScheduleProfile.LIGHT, 6.0 * 3600),
        (ScheduleProfile.AUTO, 11.0 * 3600),
        (ScheduleProfile.EVENT, 14.0 * 3600),
    ]:
        spec = DEFAULT_PROFILE_SPECS[profile]
        valid_counts = {cnt for cnt, _ in spec.sessions_choices}
        clock = FakeClock(datetime(2026, 12, 27, 10, 0, 0))
        for seed in range(25):
            mgr = AutoScheduleManager(
                profile=profile,
                state_path=tmp_path / f"{profile.value}_{seed}.json",
                time_fn=clock.monotonic,
                wall_clock_fn=clock.wall,
                rng=random.Random(seed),
            )
            st = mgr.state
            assert spec.daily_budget_hours[0] * 3600 <= st.planned_budget_seconds <= expected_budget_max
            assert len(st.session_budgets_seconds) in valid_counts
            assert sum(st.session_budgets_seconds) == pytest.approx(st.planned_budget_seconds, rel=1e-3)
            s_start = datetime.fromisoformat(st.sleep_start_iso)
            s_end = datetime.fromisoformat(st.sleep_end_iso)
            sleep_h = (s_end - s_start).total_seconds() / 3600.0
            assert spec.nightly_sleep_hours[0] <= sleep_h <= spec.nightly_sleep_hours[1]


def test_micro_humanizer_invariance_across_profiles(tmp_path: Path) -> None:
    """无论切换哪个托管档位，底层微观拟人默认配置保持不变。"""
    base_cfg = HumanizerConfig()
    assert base_cfg.imperfect_habits_enabled is True
    for profile in ScheduleProfile:
        guard = HumanBehaviorGuard(config=HumanizerConfig(), rng=random.Random(42))
        mgr = AutoScheduleManager(
            profile=profile,
            state_path=tmp_path / f"inv_{profile.value}.json",
            rng=random.Random(42),
        )
        guard.set_extra_fatigue_weight_fn(mgr.get_fatigue_weight_boost)
        assert guard.config.imperfect_habits_enabled is True
        assert guard.config.rage_click_interval_ms == base_cfg.rage_click_interval_ms
        assert guard.config.circuit_breaker_enabled == base_cfg.circuit_breaker_enabled
        assert mgr.get_fatigue_weight_boost() == 0.0


# ---------------------------------------------------------------------------
# 2. Auto 档超 10h 次日自动回血（5~6h）
# ---------------------------------------------------------------------------
def test_auto_profile_over_10h_triggers_next_day_recovery(tmp_path: Path) -> None:
    clock = FakeClock(datetime(2026, 12, 27, 9, 0, 0))
    mgr = AutoScheduleManager(
        profile=ScheduleProfile.AUTO,
        state_path=tmp_path / "auto_recovery.json",
        time_fn=clock.monotonic,
        wall_clock_fn=clock.wall,
        rng=random.Random(7),
    )
    # 模拟当天累计活跃 10.5 小时
    mgr.state.active_seconds_today = 10.5 * 3600
    mgr.save_state()

    # 推进到次日上午 9:00
    clock.advance(24 * 3600)
    decision = mgr.evaluate_rest()
    assert decision.should_rest is False
    assert mgr.state.date == "2026-12-28"
    assert mgr.state.is_recovery_day is True
    assert 5.0 * 3600 <= mgr.state.planned_budget_seconds <= 6.0 * 3600


# ---------------------------------------------------------------------------
# 3. Event 档 >= 8h 后期疲劳衰减 & 连续 2~3 天防忘关自动降级到 Auto
# ---------------------------------------------------------------------------
def test_event_fatigue_boost_after_8h_and_humanizer_integration(tmp_path: Path) -> None:
    clock = FakeClock(datetime(2026, 12, 27, 9, 0, 0))
    mgr = AutoScheduleManager(
        profile=ScheduleProfile.EVENT,
        state_path=tmp_path / "event_fatigue.json",
        time_fn=clock.monotonic,
        wall_clock_fn=clock.wall,
        rng=random.Random(3),
    )
    mgr.state.active_seconds_today = 7.9 * 3600
    assert mgr.get_fatigue_weight_boost() == 0.0

    mgr.state.active_seconds_today = 8.1 * 3600
    assert mgr.get_fatigue_weight_boost() == pytest.approx(0.25)

    # 验证接入 HumanBehaviorGuard 后，新开时段（时段内刚跑 30 分钟）的 FATIGUED 比例显著上升
    def _sample_fatigued_ratio(boost: float) -> float:
        rng = random.Random(101)
        fatigued = 0
        trials = 400
        for _ in range(trials):
            t_clock = FakeClock(datetime(2026, 12, 27, 18, 0, 0), start_mono=1000.0)
            guard = HumanBehaviorGuard(
                config=HumanizerConfig(),
                time_fn=t_clock.monotonic,
                rng=rng,
                extra_fatigue_weight_fn=lambda: boost,
            )
            t_clock.advance(2000.0)
            guard.scale_delay(0.5)
            if guard.attention_state is AttentionState.FATIGUED:
                fatigued += 1
        return fatigued / trials

    ratio_base = _sample_fatigued_ratio(0.0)
    ratio_boosted = _sample_fatigued_ratio(0.25)
    assert ratio_boosted > ratio_base + 0.15


def test_event_auto_downgrades_to_auto_after_streak(tmp_path: Path) -> None:
    clock = FakeClock(datetime(2026, 12, 27, 10, 0, 0))
    changes: list[ScheduleProfile] = []
    mgr = AutoScheduleManager(
        profile=ScheduleProfile.EVENT,
        state_path=tmp_path / "event_downgrade.json",
        time_fn=clock.monotonic,
        wall_clock_fn=clock.wall,
        rng=random.Random(11),
        on_profile_changed=changes.append,
    )
    limit = mgr.state.event_downgrade_threshold_days
    assert limit in (2, 3)
    assert mgr.state.event_consecutive_days == 1

    # 逐天推进，直到超过 streak limit
    for _ in range(limit):
        clock.advance(24 * 3600)
        mgr.evaluate_rest()

    assert mgr.profile is ScheduleProfile.AUTO
    assert mgr.state.event_consecutive_days == 0
    assert changes == [ScheduleProfile.AUTO]


# ---------------------------------------------------------------------------
# 4. 跨重启持久化 & 安静状态文案
# ---------------------------------------------------------------------------
def test_schedule_state_persists_across_restarts(tmp_path: Path) -> None:
    state_file = tmp_path / "schedule_state.json"
    clock = FakeClock(datetime(2026, 12, 27, 11, 0, 0))
    mgr1 = AutoScheduleManager(
        profile=ScheduleProfile.LIGHT,
        state_path=state_file,
        time_fn=clock.monotonic,
        wall_clock_fn=clock.wall,
        rng=random.Random(5),
    )
    clock.advance(1800)  # 30 分钟活跃
    mgr1.account_active_time()
    mgr1.save_state()
    saved_budget = mgr1.state.planned_budget_seconds
    saved_sessions = list(mgr1.state.session_budgets_seconds)

    mgr2 = AutoScheduleManager(
        profile=ScheduleProfile.LIGHT,
        state_path=state_file,
        time_fn=clock.monotonic,
        wall_clock_fn=clock.wall,
        rng=random.Random(99),
    )
    assert mgr2.state.active_seconds_today == pytest.approx(1800.0, abs=1.0)
    assert mgr2.state.planned_budget_seconds == pytest.approx(saved_budget)
    assert mgr2.state.session_budgets_seconds == saved_sessions


def test_quiet_offline_status_has_no_seconds() -> None:
    s_night = format_quiet_offline_status("nightly_sleep", 7.5 * 3600)
    assert s_night == "夜间休眠中（待明日恢复）"
    s_short = format_quiet_offline_status("daytime_offline", 35 * 60)
    assert "分钟" in s_short and "秒" not in s_short
    s_hour = format_quiet_offline_status("daytime_offline", 60 * 60)
    assert "1 小时" in s_hour and "秒" not in s_hour
    s_long = format_quiet_offline_status("daytime_offline", 120 * 60)
    assert "2 小时" in s_long and "秒" not in s_long


# ---------------------------------------------------------------------------
# 5. 游戏包名自动识别与 stop / launch
# ---------------------------------------------------------------------------
def test_detect_stop_and_launch_game_package(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ONMYOJI_GAME_PACKAGE", raising=False)

    dev = MagicMock()
    dev.shell.side_effect = [
        "mCurrentFocus=Window{abc u0 com.netease.onmyoji.bili/com.netease.onmyoji.Client}",
    ]
    assert detect_game_package(dev) == "com.netease.onmyoji.bili"

    # 前台非阴阳师时，回退到 pm list packages -3
    dev2 = MagicMock()
    dev2.shell.side_effect = [
        "mCurrentFocus=Window{abc u0 com.android.launcher3/.Launcher}",
        "package:com.android.chrome\npackage:com.netease.onmyoji.huawei\n",
    ]
    assert detect_game_package(dev2) == "com.netease.onmyoji.huawei"

    # 环境变量最高优先级
    monkeypatch.setenv("ONMYOJI_GAME_PACKAGE", "com.netease.onmyoji.custom")
    dev3 = MagicMock()
    assert detect_game_package(dev3) == "com.netease.onmyoji.custom"
    assert stop_game_app(dev3) == "com.netease.onmyoji.custom"
    dev3.shell.assert_any_call("am force-stop com.netease.onmyoji.custom")
    assert launch_game_app(dev3) == "com.netease.onmyoji.custom"
    dev3.shell.assert_any_call(
        "monkey -p com.netease.onmyoji.custom -c android.intent.category.LAUNCHER 1"
    )


# ---------------------------------------------------------------------------
# 6. 24h 耗体 ETA 节律折算（1k 保持活跃速率，1w 按 24h 占空比折算）
# ---------------------------------------------------------------------------
def test_format_stamina_eta_24h_duty_cycle() -> None:
    # 3.6 秒 / 体力 -> 活跃期 1k = 1.0h, 1w = 10.0h
    assert format_stamina_eta(100, 360.0) == "1k:1.0h/1w:10.0h"
    # Light 档日活跃 5h -> 1k 仍为 1.0h，1w 折算为 10.0 * (24 / 5) = 48.0h
    assert format_stamina_eta(100, 360.0, daily_active_hours=5.0) == "1k:1.0h/1w:48.0h"
    # Auto 档日活跃 8h -> 1k 仍为 1.0h，1w 折算为 10.0 * (24 / 8) = 30.0h
    assert format_stamina_eta(100, 360.0, daily_active_hours=8.0) == "1k:1.0h/1w:30.0h"
    # Event 档日活跃 12h -> 1k 仍为 1.0h，1w 折算为 10.0 * (24 / 12) = 20.0h
    assert format_stamina_eta(100, 360.0, daily_active_hours=12.0) == "1k:1.0h/1w:20.0h"


# ---------------------------------------------------------------------------
# 7. DSL `schedule` / `set_schedule` 与 QueueStore 持久化
# ---------------------------------------------------------------------------
def test_dsl_schedule_high_level_and_low_level() -> None:
    ir = compile_high_level_dsl("schedule light\nreturn courtyard\n")
    assert 'set_schedule("light")' in ir

    ir_med = compile_high_level_dsl("schedule medium\n")
    assert 'set_schedule("auto")' in ir_med

    ir_heavy = compile_high_level_dsl("schedule heavy\n")
    assert 'set_schedule("event")' in ir_heavy

    ir_cn_light = compile_high_level_dsl("schedule 保守\n")
    assert 'set_schedule("light")' in ir_cn_light

    ir_cn_med = compile_high_level_dsl("schedule 标准\n")
    assert 'set_schedule("auto")' in ir_cn_med

    ir_cn_heavy = compile_high_level_dsl("schedule 高强\n")
    assert 'set_schedule("event")' in ir_cn_heavy

    # 兼容旧名称
    assert 'set_schedule("light")' in compile_high_level_dsl("schedule 轻度\n")
    assert 'set_schedule("auto")' in compile_high_level_dsl("schedule 中度\n")
    assert 'set_schedule("event")' in compile_high_level_dsl("schedule 重度\n")
    ir_cn_legacy = compile_high_level_dsl("schedule 活动\n")
    assert 'set_schedule("event")' in ir_cn_legacy

    with pytest.raises(HighLevelSyntaxError):
        compile_high_level_dsl("schedule turbo\n")

    recorded: list[str] = []
    interp = ScriptInterpreter(
        run_exploration=lambda cfg: ExplorationStats(),
        run_realm_raid=lambda cfg: None,  # type: ignore[arg-type,return-value]
        set_schedule=recorded.append,
    )
    st: ScriptState = interp.execute(
        'schedule light\nlog(schedule_profile)\nschedule medium\nset_schedule("heavy")\n'
    )
    assert recorded == ["light", "auto", "event"]
    assert st.schedule_profile == "event"

    with pytest.raises(ScriptRuntimeError):
        interp.execute('set_schedule("invalid_mode")\n')


def test_queue_store_persists_schedule_profile(tmp_path: Path) -> None:
    store = QueueStore(tmp_path / "tui_queue.json")
    assert store.load_schedule_profile() is ScheduleProfile.AUTO
    store.save([], return_to_courtyard=False, schedule_profile=ScheduleProfile.LIGHT)
    assert store.load_schedule_profile() is ScheduleProfile.LIGHT
    tasks, ret = store.load()
    assert tasks == [] and ret is False
    assert ScheduleProfile.LIGHT.label == "保守"
    assert ScheduleProfile.AUTO.label == "标准"
    assert ScheduleProfile.EVENT.label == "高强"
    assert normalize_schedule_profile("medium") is ScheduleProfile.AUTO
    assert normalize_schedule_profile("heavy") is ScheduleProfile.EVENT
    assert normalize_schedule_profile("保守") is ScheduleProfile.LIGHT
    assert normalize_schedule_profile("标准") is ScheduleProfile.AUTO
    assert normalize_schedule_profile("高强") is ScheduleProfile.EVENT
    assert normalize_schedule_profile("轻度") is ScheduleProfile.LIGHT
    assert normalize_schedule_profile("中度") is ScheduleProfile.AUTO
    assert normalize_schedule_profile("重度") is ScheduleProfile.EVENT
    assert normalize_schedule_profile("活动") is ScheduleProfile.EVENT


# ---------------------------------------------------------------------------
# 8. QueueExecutor 完整联调：白天离线关加成 + 关输入管道 + 关游戏 -> 唤醒拉起游戏
# ---------------------------------------------------------------------------
def test_queue_executor_daytime_offline_stops_and_relaunches_game(tmp_path: Path) -> None:
    clock = FakeClock(datetime(2026, 12, 27, 13, 0, 0))
    short_specs = dict(DEFAULT_PROFILE_SPECS)
    short_specs[ScheduleProfile.LIGHT] = dc_replace(
        DEFAULT_PROFILE_SPECS[ScheduleProfile.LIGHT],
        inter_session_offline_minutes=(2.0 / 60.0, 2.0 / 60.0),
    )
    mgr = AutoScheduleManager(
        profile=ScheduleProfile.LIGHT,
        state_path=tmp_path / "exec_sched.json",
        specs=short_specs,
        time_fn=clock.monotonic,
        wall_clock_fn=clock.wall,
        rng=random.Random(1),
    )
    # 制造一个已达单段活跃上限的状态，确保下一次安全检查触发白天离线
    mgr.state.planned_budget_seconds = 1800.0
    mgr.state.session_budgets_seconds = [600.0, 600.0, 600.0]
    mgr.state.current_session_index = 0
    mgr.state.current_session_active_seconds = 650.0
    mgr.state.active_seconds_today = 650.0

    events: list[str] = []
    snapshots = []

    fake_device = MagicMock()
    fake_ctrl = MagicMock()
    fake_ctrl.device = fake_device
    fake_ctrl.close.side_effect = lambda: events.append("ctrl_close")

    fake_bot = MagicMock()
    fake_bot.controller = fake_ctrl
    fake_bot.capturer = MagicMock(device=fake_device)
    fake_bot.detect_current_scene.return_value = (Scene.COURTYARD, np.zeros((10, 10, 3), dtype=np.uint8))
    fake_bot.navigate_to.return_value = True

    fake_bonus = MagicMock()
    fake_bonus.active_bonuses = frozenset({"exp100"})
    fake_bonus.cleanup.side_effect = lambda bot, **kw: events.append("bonus_cleanup")

    def fake_stop(device: Any) -> str:
        events.append("stop_game")
        return "com.netease.onmyoji"

    def fake_launch(device: Any, pkg: Any = None) -> str:
        events.append(f"launch_game:{pkg}")
        return str(pkg or "com.netease.onmyoji")

    ctrl = ExecutionController()
    ctrl.sleep = lambda sec: clock.advance(sec)  # type: ignore[method-assign]

    executor = QueueExecutor(
        bot_factory=lambda: fake_bot,
        controller=ctrl,
        on_snapshot=snapshots.append,
        bonus_manager=fake_bonus,
        schedule_manager=mgr,
        stop_game_app_fn=fake_stop,
        launch_game_app_fn=fake_launch,
    )

    task = QueuedTask(
        task_type=TaskType.CUSTOM_SCRIPT,
        config=CustomScriptConfig(name="noop", code='log("ok")\n'),
    )
    final_snap = executor.run_queue([task])

    assert "bonus_cleanup" in events
    assert "ctrl_close" in events
    assert "stop_game" in events
    assert "launch_game:com.netease.onmyoji" in events
    assert events.index("bonus_cleanup") < events.index("stop_game") < events.index("launch_game:com.netease.onmyoji")
    assert any(s.current_scene == "已离线" and "离线休整中" in s.progress_text for s in snapshots)
    assert final_snap.completed_tasks == 1
    assert mgr.state.current_session_index == 1


# ---------------------------------------------------------------------------
# 9. elapsed（有效活跃耗时）vs wall_elapsed（墙上总耗时）与时钟谓词语法
# ---------------------------------------------------------------------------
def test_elapsed_excludes_offline_pause_while_wall_elapsed_includes_it() -> None:
    clock = FakeClock(datetime(2026, 12, 27, 10, 0, 0), start_mono=1000.0)
    st = ScriptState(_clock=clock.monotonic, _wall_clock=clock.wall)
    st.started_at = clock.monotonic()
    st.stamina_consumed = 300

    # 活跃运行 30 分钟
    clock.advance(1800.0)
    assert st.elapsed_seconds == pytest.approx(1800.0)
    assert st.wall_elapsed_seconds == pytest.approx(1800.0)

    # 进入 2 小时离线休整
    st.begin_clock_pause()
    clock.advance(7200.0)
    # 离线期间 elapsed 保持冻结，wall_elapsed 正常增长
    assert st.elapsed_seconds == pytest.approx(1800.0)
    assert st.wall_elapsed_seconds == pytest.approx(9000.0)
    st.end_clock_pause()

    # 唤醒后再活跃运行 30 分钟（累计活跃 1h，墙上 3h）
    clock.advance(1800.0)
    assert st.elapsed_hours == pytest.approx(1.0)
    assert st.wall_elapsed_hours == pytest.approx(3.0)
    assert st.excluded_seconds == pytest.approx(7200.0)
    # stamina_per_hour 按有效活跃小时计算，不被离线拉低
    assert st.stamina_per_hour == pytest.approx(300.0)


def test_clock_predicates_high_level_and_midnight_wrap() -> None:
    ir = compile_high_level_dsl(
        'stop when elapsed >= 4h or wall_elapsed >= 24h or after 23:30 or before 8:00 or between 23:00 and 07:00 or clock >= 22:15\n'
        'return courtyard\n'
    )
    assert "elapsed_seconds >= 14400" in ir
    assert "wall_elapsed_seconds >= 86400" in ir
    assert 'after("23:30")' in ir
    assert 'before("08:00")' in ir
    assert 'between("23:00", "07:00")' in ir
    assert 'clock >= "22:15"' in ir

    # 引号内的文本不会被误改写
    ir_str = compile_high_level_dsl('log "after 23:30"\n')
    assert '"after 23:30"' in ir_str

    with pytest.raises(HighLevelSyntaxError):
        compile_high_level_dsl("stop when after 25:00\nreturn courtyard\n")

    # 运行时验证：正常时段、跨午夜区间、临界点
    clock = FakeClock(datetime(2026, 12, 27, 23, 45, 0))
    logs: list[str] = []
    interp = ScriptInterpreter(
        run_exploration=lambda cfg: ExplorationStats(),
        run_realm_raid=lambda cfg: None,  # type: ignore[arg-type,return-value]
        clock_fn=clock.monotonic,
        wall_clock_fn=clock.wall,
        log_fn=logs.append,
    )
    interp.execute(
        'log(clock)\n'
        'log(after("23:30"))\n'
        'log(before("08:00"))\n'
        'log(between("23:00", "07:00"))\n'
        'log(between("12:00", "14:00"))\n'
    )
    assert logs == ["23:45", "True", "False", "True", "False"]

    # 推进到次日凌晨 02:30，跨午夜 between("23:00", "07:00") 仍为 True，before("08:00") 为 True
    clock.dt = datetime(2026, 12, 28, 2, 30, 0)
    logs.clear()
    interp.execute('log(between("23:00", "07:00"))\nlog(before("08:00"))\n')
    assert logs == ["True", "True"]

    # 推进到上午 09:00，跨午夜区间为 False
    clock.dt = datetime(2026, 12, 28, 9, 0, 0)
    logs.clear()
    interp.execute('log(between("23:00", "07:00"))\nlog(after("08:00"))\n')
    assert logs == ["False", "True"]

    with pytest.raises(ScriptRuntimeError):
        interp.execute('log(after("24:00"))\n')


def test_executor_offline_does_not_falsely_trip_stop_when_elapsed(tmp_path: Path) -> None:
    """核心冲突验证：stop when elapsed >= 30m 经历 2 小时离线休整后不会提前终止。"""
    clock = FakeClock(datetime(2026, 12, 27, 13, 0, 0), start_mono=1000.0)
    short_specs = dict(DEFAULT_PROFILE_SPECS)
    short_specs[ScheduleProfile.LIGHT] = dc_replace(
        DEFAULT_PROFILE_SPECS[ScheduleProfile.LIGHT],
        inter_session_offline_minutes=(120.0, 120.0),  # 2 小时白天离线
    )
    mgr = AutoScheduleManager(
        profile=ScheduleProfile.LIGHT,
        state_path=tmp_path / "conflict_sched.json",
        specs=short_specs,
        time_fn=clock.monotonic,
        wall_clock_fn=clock.wall,
        rng=random.Random(2),
    )
    # 设定第 1 段预算为 900s（15 分钟），第 2 段预算为 3600s
    mgr.state.planned_budget_seconds = 4500.0
    mgr.state.session_budgets_seconds = [900.0, 3600.0]
    mgr.state.current_session_index = 0
    mgr.state.current_session_active_seconds = 0.0
    mgr.state.active_seconds_today = 0.0

    fake_device = MagicMock()
    fake_ctrl = MagicMock(device=fake_device)
    fake_bot = MagicMock()
    fake_bot.controller = fake_ctrl
    fake_bot.capturer = MagicMock(device=fake_device)
    fake_bot.detect_current_scene.return_value = (Scene.COURTYARD, np.zeros((10, 10, 3), dtype=np.uint8))
    fake_bot.navigate_to.return_value = True
    fake_bot.get_current_text_on_scene_element.return_value = "5000"

    ctrl = ExecutionController()
    ctrl.sleep = lambda sec: clock.advance(sec)  # type: ignore[method-assign]

    # 每次探索耗时 10 分钟（600s），记录运行了多少次探索
    explore_calls = 0

    class _FakeExploreRunner:
        def __init__(self, bot: Any, cfg: Any, **kw: Any) -> None:
            self.sleep_fn = kw.get("sleep_fn")
            self.stats = ExplorationStats()

        def run(self) -> ExplorationStats:
            nonlocal explore_calls
            explore_calls += 1
            clock.advance(600.0)
            if self.sleep_fn is not None:
                self.sleep_fn(1.0)
            self.stats.chapters_completed = 1
            return self.stats

    executor = QueueExecutor(
        bot_factory=lambda: fake_bot,
        controller=ctrl,
        explore_runner_factory=_FakeExploreRunner,
        schedule_manager=mgr,
        stop_game_app_fn=lambda dev: "com.netease.onmyoji",
        launch_game_app_fn=lambda dev, pkg=None: "com.netease.onmyoji",
    )

    # stop when elapsed >= 30m：第 2 次探索后累计 20m > 15m 触发 2h 离线；
    # 唤醒后若未扣除离线时间则 elapsed=2h20m 会直接停在 2 次；
    # 扣除离线时间后 elapsed=20m < 30m，必须继续跑第 3 次达到 30m 后再停止！
    dsl_code = (
        "stop when elapsed >= 30m\n"
        "repeat:\n"
        "    explore hard for 1 chapters\n"
    )
    task = QueuedTask(
        task_type=TaskType.CUSTOM_SCRIPT,
        config=CustomScriptConfig(name="elapsed_test", code=dsl_code),
    )
    executor.run_queue([task])

    assert mgr.state.current_session_index == 1  # 确实经历了一次 2 小时离线
    assert explore_calls == 3  # 离线后没有被误杀，完整跑满 30 分钟活跃时长


def test_switching_schedule_profile_during_nightly_sleep_wakes_immediately(tmp_path) -> None:
    """运行中处于夜间休眠时切换托管模式（如 保守 -> 高强），应在 1 秒内立即唤醒恢复运行。"""
    import threading
    from datetime import datetime
    from unittest.mock import MagicMock
    from onmyoji.scheduler import AutoScheduleManager, ScheduleProfile
    from onmyoji.tasks import ExplorationStats, StopReason
    from onmyoji.tui.runner import (
        ExecutionController,
        QueueExecutor,
        QueuedTask,
        TaskType,
        build_default_exploration_config,
    )
    from onmyoji.types.scene import Scene

    # 模拟凌晨 00:05，保守模式已进入夜间休眠（前一日 23:30 ~ 次日 07:30）
    now_dt = datetime(2026, 12, 30, 0, 5, 0)
    mgr = AutoScheduleManager(
        profile=ScheduleProfile.LIGHT,
        state_path=tmp_path / "sched.json",
        wall_clock_fn=lambda: now_dt,
    )
    mgr._state.sleep_start_iso = datetime(2026, 12, 29, 23, 30, 0).isoformat()
    mgr._state.sleep_end_iso = datetime(2026, 12, 30, 7, 30, 0).isoformat()
    assert mgr.evaluate_rest().should_rest is True

    entered_sleep = threading.Event()
    launched = []

    class _FakeBot:
        def __init__(self):
            self.controller = MagicMock()
            self.capturer = MagicMock()

        def detect_current_scene(self):
            return Scene.COURTYARD, MagicMock()

        def navigate_to(self, scene):
            return None

    class _StubExplore:
        def __init__(self, bot, cfg, sleep_fn=None):
            pass

        def run(self):
            return ExplorationStats(
                chapters_completed=1,
                battles_completed=1,
                stamina_consumed=3,
                stopped_scene=Scene.EXPLORATION_MAP,
                stop_reason=StopReason.MAX_CHAPTERS_REACHED,
            )

    def _on_snap(snap):
        if snap.current_scene == "夜间休眠":
            entered_sleep.set()

    ctrl = ExecutionController()
    executor = QueueExecutor(
        lambda: _FakeBot(),  # type: ignore[arg-type]
        ctrl,
        on_snapshot=_on_snap,
        explore_runner_factory=_StubExplore,
        schedule_manager=mgr,
        stop_game_app_fn=lambda dev: "com.netease.onmyoji",
        launch_game_app_fn=lambda dev, pkg=None: launched.append(pkg),
        ensure_game_running_fn=lambda dev, *, sleep_fn=None: (False, "com.netease.onmyoji"),
    )

    result_holder = []

    def _run():
        result_holder.append(
            executor.run_queue(
                [QueuedTask(task_type=TaskType.EXPLORATION, config=build_default_exploration_config(max_chapters=1))]
            )
        )

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    assert entered_sleep.wait(timeout=3.0), "expected executor to enter nightly_sleep"

    # 切换到高强模式 -> 应立即唤醒并执行完任务，而不是继续睡到早上 7:30
    mgr.set_profile(ScheduleProfile.EVENT)
    t.join(timeout=3.0)
    assert not t.is_alive(), "executor stayed stuck in nightly_sleep after profile switch"
    assert launched == ["com.netease.onmyoji"]
    assert result_holder and result_holder[0].completed_tasks == 1
