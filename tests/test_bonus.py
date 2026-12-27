from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

from onmyoji.dsl import config_to_dsl_call, validate_script
from onmyoji.dsl_frontend import HighLevelSyntaxError, compile_high_level_dsl
from onmyoji.types.scene import Scene
from onmyoji.tasks.battle_preset import BATTLE_PRESET_LAYOUTS
from onmyoji.tasks.bonus import (
    BonusApplyResult,
    BonusManager,
    BonusType,
    classify_switch_on,
    format_bonuses,
    normalize_bonus,
    normalize_bonuses,
)
from onmyoji.tasks.exploration import ExplorationConfig, ExplorationStats, StopReason
from onmyoji.tasks.realm_raid import RealmRaidConfig, RealmRaidStats, RealmRaidStopReason
from onmyoji.tasks.soul_zone import SoulDungeon, SoulZoneConfig, SoulZoneStats, SoulZoneStopReason
from onmyoji.tui.queue_store import QueueStore
from onmyoji.tui.runner import (
    ConfigMode,
    ExecutionController,
    HumanBehaviorGuard,
    QueueExecutor,
    QueuedTask,
    TaskType,
    build_default_exploration_config,
    build_default_realm_config,
    build_default_soul_zone_config,
)


# ---------------------------------------------------------------------------
# 1. Bonus normalization & formatting
# ---------------------------------------------------------------------------
def test_normalize_bonus_aliases_and_errors() -> None:
    assert normalize_bonus(BonusType.SOUL) is BonusType.SOUL
    assert normalize_bonus("soul") is BonusType.SOUL
    assert normalize_bonus("御魂") is BonusType.SOUL
    assert normalize_bonus("orochi") is BonusType.SOUL
    assert normalize_bonus("awakening") is BonusType.AWAKENING
    assert normalize_bonus("觉醒") is BonusType.AWAKENING
    assert normalize_bonus("coin100") is BonusType.COIN_100
    assert normalize_bonus("金币100%") is BonusType.COIN_100
    assert normalize_bonus("exp_100") is BonusType.EXP_100
    assert normalize_bonus("经验100%") is BonusType.EXP_100
    assert normalize_bonus("exp50") is BonusType.EXP_50
    assert normalize_bonus("经验50%") is BonusType.EXP_50

    with pytest.raises(ValueError):
        normalize_bonus("unknown_buff")


def test_normalize_bonuses_dedup_ordering_and_format() -> None:
    res = normalize_bonuses(["exp50", "soul", "EXP100", "御魂", "coin_100"])
    assert res == (
        BonusType.SOUL,
        BonusType.COIN_100,
        BonusType.EXP_100,
        BonusType.EXP_50,
    )
    assert normalize_bonuses(None) == ()
    assert normalize_bonuses("") == ()
    assert normalize_bonuses("exp100, coin100") == (
        BonusType.COIN_100,
        BonusType.EXP_100,
    )
    assert format_bonuses(res) == "御魂+金币100%+经验100%+经验50%"
    assert format_bonuses(()) == ""


# ---------------------------------------------------------------------------
# 2. Rotating-icon-safe switch color classifier
# ---------------------------------------------------------------------------
def test_classify_switch_on_solid_bar_colors() -> None:
    # Golden-yellow ON bar (BGR ≈ (28, 134, 179))
    on_patch = np.full((12, 40, 3), (28, 134, 179), dtype=np.uint8)
    assert classify_switch_on(on_patch) is True

    # Dark-red OFF bar (BGR ≈ (48, 50, 140))
    off_patch = np.full((12, 40, 3), (48, 50, 140), dtype=np.uint8)
    assert classify_switch_on(off_patch) is False

    # Neutral / parchment background (permanent bonus / blank)
    neutral_patch = np.full((12, 40, 3), (180, 195, 205), dtype=np.uint8)
    assert classify_switch_on(neutral_patch) is None


# ---------------------------------------------------------------------------
# 3. BonusManager smart diff reuse, scene routing & cleanup
# ---------------------------------------------------------------------------
def test_bonus_manager_smart_diff_reuse_and_cleanup() -> None:
    calls: list[tuple[Scene, tuple[BonusType, ...], tuple[BonusType, ...]]] = []

    def fake_apply(bot, scene, *, turn_on=(), turn_off=(), action_retries=3):
        on_t = normalize_bonuses(turn_on)
        off_t = normalize_bonuses(turn_off)
        calls.append((scene, on_t, off_t))
        return BonusApplyResult(
            success=True,
            scene=scene,
            turned_on=on_t,
            turned_off=off_t,
            observed_on=on_t,
            observed_all=tuple(set(on_t) | set(off_t)),
        )

    bot = MagicMock()
    bot.detect_current_scene.return_value = (Scene.COURTYARD, None)
    bot.navigate_to.return_value = True

    mgr = BonusManager(apply_fn=fake_apply)

    # Task 1: turn ON exp100 + coin100
    r1 = mgr.sync_for_task(bot, [BonusType.EXP_100, BonusType.COIN_100], task_kind="exploration")
    assert r1.success
    assert len(calls) == 1
    assert calls[0] == (Scene.COURTYARD, (BonusType.COIN_100, BonusType.EXP_100), ())
    assert mgr.active_bonuses == (BonusType.COIN_100, BonusType.EXP_100)

    # Task 2: same bonuses -> 0 apply calls (reused!)
    r2 = mgr.sync_for_task(bot, [BonusType.COIN_100, BonusType.EXP_100], task_kind="exploration")
    assert r2.success
    assert len(calls) == 1

    # Task 3: switch to soul + coin100 -> only OFF exp100 and ON soul
    r3 = mgr.sync_for_task(bot, [BonusType.SOUL, BonusType.COIN_100], task_kind="soul_zone")
    assert r3.success
    assert len(calls) == 2
    assert calls[1] == (Scene.COURTYARD, (BonusType.SOUL,), (BonusType.EXP_100,))
    assert mgr.active_bonuses == (BonusType.SOUL, BonusType.COIN_100)

    # Cleanup: turns OFF all managed bonuses (soul + coin100)
    rc = mgr.cleanup(bot)
    assert rc.success
    assert len(calls) == 3
    assert calls[2] == (Scene.COURTYARD, (), (BonusType.SOUL, BonusType.COIN_100))
    assert mgr.active_bonuses == ()
    assert mgr.managed_bonuses == ()

    # Second cleanup is a no-op
    rc2 = mgr.cleanup(bot)
    assert rc2.success
    assert len(calls) == 3


def test_bonus_manager_battle_prepare_vs_realm_raid_courtyard() -> None:
    calls: list[tuple[Scene, tuple[BonusType, ...], tuple[BonusType, ...]]] = []

    def fake_apply(bot, scene, *, turn_on=(), turn_off=(), action_retries=3):
        on_t = normalize_bonuses(turn_on)
        off_t = normalize_bonuses(turn_off)
        calls.append((scene, on_t, off_t))
        return BonusApplyResult(
            success=True,
            scene=scene,
            turned_on=on_t,
            turned_off=off_t,
            observed_on=on_t,
            observed_all=tuple(set(on_t) | set(off_t)),
        )

    bot = MagicMock()
    bot.detect_current_scene.return_value = (Scene.BATTLE_PREPARE, None)
    bot.navigate_to.return_value = True

    mgr = BonusManager(apply_fn=fake_apply)

    # Exploration in BATTLE_PREPARE toggling exp100 -> stays in BATTLE_PREPARE
    r1 = mgr.sync_for_task(bot, [BonusType.EXP_100], task_kind="exploration")
    assert r1.success
    assert calls[-1] == (Scene.BATTLE_PREPARE, (BonusType.EXP_100,), ())
    bot.navigate_to.assert_not_called()

    # Exploration in BATTLE_PREPARE requesting soul (not visible there) -> navigates to COURTYARD
    r2 = mgr.sync_for_task(bot, [BonusType.SOUL], task_kind="exploration")
    assert r2.success
    assert calls[-1] == (Scene.COURTYARD, (BonusType.SOUL,), (BonusType.EXP_100,))
    bot.navigate_to.assert_called_with(Scene.COURTYARD)

    # Realm Raid in BATTLE_PREPARE -> NEVER toggles in BATTLE_PREPARE, must go to COURTYARD
    bot.navigate_to.reset_mock()
    r3 = mgr.sync_for_task(
        bot,
        [BonusType.COIN_100],
        task_kind="realm_raid",
        allow_battle_prepare=False,
    )
    assert r3.success
    assert calls[-1] == (Scene.COURTYARD, (BonusType.COIN_100,), (BonusType.SOUL,))
    bot.navigate_to.assert_called_once_with(Scene.COURTYARD)


# ---------------------------------------------------------------------------
# 4. Unified Scene.BATTLE_PREPARE preset layout
# ---------------------------------------------------------------------------
def test_battle_prepare_preset_layout_registered() -> None:
    assert Scene.BATTLE_PREPARE in BATTLE_PRESET_LAYOUTS
    layout = BATTLE_PRESET_LAYOUTS[Scene.BATTLE_PREPARE]
    assert layout.has_deploy_button is True
    assert layout.entry_center.x == 76
    assert layout.entry_center.y == 854


# ---------------------------------------------------------------------------
# 5. DSL frontend & IR bonuses support
# ---------------------------------------------------------------------------
def test_dsl_frontend_and_ir_bonus_modifier() -> None:
    src = """
explore hard (exp, drop) with "默认/探索" bonus (exp100, coin100) for 2 chapters
orochi "悲鸣" bonus soul for 10 battles
raid bonus coin100 until tickets == 0
"""
    ir = compile_high_level_dsl(src)
    assert 'bonuses=["exp_100", "coin_100"]' in ir
    assert 'bonuses=["soul"]' in ir
    assert 'bonuses=["coin_100"]' in ir

    # Compiled IR must also validate cleanly in the IR validator
    validate_script(ir)


def test_dsl_frontend_invalid_bonus_raises() -> None:
    with pytest.raises(HighLevelSyntaxError):
        compile_high_level_dsl('orochi "悲鸣" bonus invalid_buff for 5 battles')


def test_config_to_dsl_call_preserves_bonuses() -> None:
    exp_cfg = build_default_exploration_config(bonuses=[BonusType.EXP_100, BonusType.COIN_100])
    name, kwargs = config_to_dsl_call(exp_cfg)
    assert name == "explore"
    assert kwargs["bonuses"] == ["coin_100", "exp_100"]

    soul_cfg = build_default_soul_zone_config(bonuses=[BonusType.SOUL])
    soul_name, soul_kwargs = config_to_dsl_call(soul_cfg)
    assert soul_name == "soul_zone"
    assert soul_kwargs["bonuses"] == ["soul"]


# ---------------------------------------------------------------------------
# 6. QueueStore persistence & config_summary
# ---------------------------------------------------------------------------
def test_queue_store_roundtrip_and_summary_with_bonuses(tmp_path: Path) -> None:
    tasks = [
        QueuedTask(
            task_type=TaskType.EXPLORATION,
            config=build_default_exploration_config(bonuses=[BonusType.EXP_100, BonusType.COIN_100]),
            config_mode=ConfigMode.SIMPLE,
        ),
        QueuedTask(
            task_type=TaskType.REALM_RAID,
            config=build_default_realm_config(bonuses=[BonusType.COIN_100]),
            config_mode=ConfigMode.SIMPLE,
        ),
        QueuedTask(
            task_type=TaskType.SOUL_ZONE,
            config=build_default_soul_zone_config(
                dungeon=SoulDungeon.OROCHI,
                stage="悲鸣",
                bonuses=[BonusType.SOUL, BonusType.COIN_100],
            ),
            config_mode=ConfigMode.SIMPLE,
        ),
    ]

    assert "加成:金币100%+经验100%" in tasks[0].config_summary()
    assert "加成:金币100%" in tasks[1].config_summary()
    assert "加成:御魂+金币100%" in tasks[2].config_summary()

    store = QueueStore(tmp_path / "queue.json")
    store.save(tasks)
    loaded, found = store.load()

    assert found is True
    assert len(loaded) == 3
    assert loaded[0].config.bonuses == (BonusType.COIN_100, BonusType.EXP_100)
    assert loaded[1].config.bonuses == (BonusType.COIN_100,)
    assert loaded[2].config.bonuses == (BonusType.SOUL, BonusType.COIN_100)


# ---------------------------------------------------------------------------
# 7. QueueExecutor cross-task bonus reuse + auto-cleanup at queue end
# ---------------------------------------------------------------------------
def test_queue_executor_reuses_bonuses_and_cleans_up_on_finish() -> None:
    events: list[str] = []

    def fake_apply(bot, scene, *, turn_on=(), turn_off=(), action_retries=3):
        on_t = normalize_bonuses(turn_on)
        off_t = normalize_bonuses(turn_off)
        events.append(
            f"bonus:{scene.name}:on={[b.value for b in on_t]}:off={[b.value for b in off_t]}"
        )
        return BonusApplyResult(
            success=True,
            scene=scene,
            turned_on=on_t,
            turned_off=off_t,
            observed_on=on_t,
            observed_all=tuple(set(on_t) | set(off_t)),
        )

    bot = MagicMock()
    bot.detect_current_scene.return_value = (Scene.COURTYARD, None)
    bot.navigate_to.return_value = True

    def make_exp_runner(b, cfg, **kwargs):
        runner = MagicMock()

        def _run():
            events.append(f"run:explore:{[x.value for x in cfg.bonuses]}")
            return ExplorationStats()

        runner.run.side_effect = _run
        return runner

    def make_soul_runner(b, cfg, **kwargs):
        runner = MagicMock()

        def _run():
            events.append(f"run:soul:{[x.value for x in cfg.bonuses]}")
            return SoulZoneStats()

        runner.run.side_effect = _run
        return runner

    def make_realm_runner(b, cfg, **kwargs):
        runner = MagicMock()

        def _run():
            events.append(f"run:realm:{[x.value for x in cfg.bonuses]}")
            return RealmRaidStats()

        runner.run.side_effect = _run
        return runner

    executor = QueueExecutor(
        bot_factory=lambda: bot,
        controller=ExecutionController(),
        explore_runner_factory=make_exp_runner,
        soul_zone_runner_factory=make_soul_runner,
        realm_runner_factory=make_realm_runner,
        bonus_manager=BonusManager(apply_fn=fake_apply),
    )

    queue = [
        QueuedTask(
            task_type=TaskType.EXPLORATION,
            config=ExplorationConfig(bonuses=(BonusType.EXP_100, BonusType.COIN_100)),
        ),
        QueuedTask(
            task_type=TaskType.EXPLORATION,
            config=ExplorationConfig(bonuses=(BonusType.EXP_100, BonusType.COIN_100)),
        ),
        QueuedTask(
            task_type=TaskType.SOUL_ZONE,
            config=SoulZoneConfig(bonuses=(BonusType.SOUL, BonusType.COIN_100)),
        ),
        QueuedTask(
            task_type=TaskType.REALM_RAID,
            config=RealmRaidConfig(bonuses=(BonusType.COIN_100,)),
        ),
    ]

    executor.run_queue(queue)

    assert events == [
        "bonus:COURTYARD:on=['coin_100', 'exp_100']:off=[]",
        "run:explore:['coin_100', 'exp_100']",
        # Task 2 reuses coin_100 + exp_100 -> NO bonus toggle!
        "run:explore:['coin_100', 'exp_100']",
        # Task 3 switches diff only: ON soul, OFF exp_100
        "bonus:COURTYARD:on=['soul']:off=['exp_100']",
        "run:soul:['soul', 'coin_100']",
        # Task 4 (Realm Raid) switches diff only: OFF soul, keep coin_100
        "bonus:COURTYARD:on=[]:off=['soul']",
        "run:realm:['coin_100']",
        # Auto-cleanup at queue end
        "bonus:COURTYARD:on=[]:off=['coin_100']",
    ]


# ---------------------------------------------------------------------------
# 8. Bright background switch detection & single-click poll without oscillation
# ---------------------------------------------------------------------------
def test_classify_switch_on_bright_courtyard_background() -> None:
    # Bright semi-transparent Courtyard OFF bar (G=88, R-G=80, G-B=8) -> False
    bright_off = np.full((12, 40, 3), (80, 88, 168), dtype=np.uint8)
    assert classify_switch_on(bright_off) is False


def test_apply_bonus_changes_waits_for_animation_without_double_clicking(monkeypatch) -> None:
    from onmyoji.tasks import bonus as bonus_mod
    from onmyoji.tasks.bonus import BonusRow, apply_bonus_changes

    on_frame = np.zeros((900, 1600, 3), dtype=np.uint8)
    on_frame[355:390, 960:1080] = (28, 134, 179)   # coin_100 ON
    on_frame[270:305, 960:1080] = (48, 50, 140)    # soul OFF

    # After clicking coin_100 OFF: frame 1 still ON (animation in flight), frame 2 settled OFF
    coin_off_frame = on_frame.copy()
    coin_off_frame[355:390, 960:1080] = (48, 50, 140)

    # After clicking soul ON: frame 1 still OFF, frame 2 settled ON
    both_done_frame = coin_off_frame.copy()
    both_done_frame[270:305, 960:1080] = (28, 134, 179)

    frames = [
        on_frame,         # initial open check
        on_frame,         # poll 1 after clicking coin_100 (still animating)
        coin_off_frame,   # poll 2 after clicking coin_100 -> settled OFF!
        coin_off_frame,   # poll 1 after clicking soul (still animating)
        both_done_frame,  # poll 2 after clicking soul -> settled ON!
    ]
    idx = {"i": 0}

    def fake_capture():
        f = frames[min(idx["i"], len(frames) - 1)]
        idx["i"] += 1
        return f

    bot = MagicMock()
    bot.capturer.capture.side_effect = fake_capture

    initial_rows = [
        BonusRow(bonus_type=BonusType.SOUL, center_y=286, is_on=False, label="御魂"),
        BonusRow(bonus_type=BonusType.COIN_100, center_y=372, is_on=True, label="金币100%"),
    ]
    monkeypatch.setattr(bonus_mod, "parse_bonus_popup", lambda _img: list(initial_rows))
    monkeypatch.setattr(bonus_mod, "_dismiss_bonus_popup", lambda *_a, **_kw: None)

    now = {"t": 0.0}
    def fake_time():
        now["t"] += 0.1
        return now["t"]

    res = apply_bonus_changes(
        bot,
        Scene.COURTYARD,
        turn_on=[BonusType.SOUL],
        turn_off=[BonusType.COIN_100],
        sleep_fn=lambda _: None,
        time_fn=fake_time,
    )
    assert res.success is True
    assert res.turned_off == (BonusType.COIN_100,)
    assert res.turned_on == (BonusType.SOUL,)
    # Must click ONCE for coin_100 and ONCE for soul (total 2 clicks, zero oscillation!)
    assert bot.controller.click.call_count == 2


def test_preset_not_found_raises_runtime_error() -> None:
    from onmyoji.tasks.battle_preset import (
        BattlePresetResult,
        BattlePresetStatus,
        raise_if_preset_not_found,
    )

    # Applied / skipped should NOT raise
    raise_if_preset_not_found(
        BattlePresetResult(applied=True, status=BattlePresetStatus.APPLIED),
        "御魂/魂土20s",
    )
    # Missing team -> raises RuntimeError with visible teams
    with pytest.raises(RuntimeError, match="魂土20s"):
        raise_if_preset_not_found(
            BattlePresetResult(
                applied=False,
                status=BattlePresetStatus.TEAM_NOT_FOUND,
                seen_labels=("魂土20s",),
            ),
            "御魂/魂土",
        )
    # Missing group -> raises RuntimeError
    with pytest.raises(RuntimeError, match="未找到预设分组"):
        raise_if_preset_not_found(
            BattlePresetResult(
                applied=False,
                status=BattlePresetStatus.GROUP_NOT_FOUND,
                seen_labels=("默认", "御魂"),
            ),
            "不存在分组/魂土",
        )


# ---------------------------------------------------------------------------
# 9. BonusManager proximity principle (就近原则) & safe dismiss per scene
# ---------------------------------------------------------------------------
def test_bonus_manager_proximity_in_local_scenes_and_fallback() -> None:
    calls: list[tuple[Scene, tuple[BonusType, ...], tuple[BonusType, ...]]] = []

    def fake_apply(bot, scene, *, turn_on=(), turn_off=(), action_retries=3):
        on_t = normalize_bonuses(turn_on)
        off_t = normalize_bonuses(turn_off)
        calls.append((scene, on_t, off_t))
        return BonusApplyResult(
            success=True,
            scene=scene,
            turned_on=on_t,
            turned_off=off_t,
            observed_on=on_t,
            observed_all=tuple(set(on_t) | set(off_t)),
        )

    bot = MagicMock()
    bot.navigate_to.return_value = True
    mgr = BonusManager(apply_fn=fake_apply)

    # 1) 在御魂详情页直接开御魂加成 -> 就地切换，不回庭院
    bot.detect_current_scene.return_value = (Scene.SOUL_ZONE_DETAIL, None)
    r1 = mgr.sync_for_task(bot, [BonusType.SOUL], task_kind="soul_zone")
    assert r1.success
    assert calls[-1] == (Scene.SOUL_ZONE_DETAIL, (BonusType.SOUL,), ())
    bot.navigate_to.assert_not_called()

    # 2) 在探索大地图切换为金币100%+经验100%（需关闭御魂）-> 探索大地图可见全部5种，就地切换
    bot.detect_current_scene.return_value = (Scene.EXPLORATION_MAP, None)
    r2 = mgr.sync_for_task(bot, [BonusType.COIN_100, BonusType.EXP_100], task_kind="exploration")
    assert r2.success
    assert calls[-1] == (
        Scene.EXPLORATION_MAP,
        (BonusType.COIN_100, BonusType.EXP_100),
        (BonusType.SOUL,),
    )
    bot.navigate_to.assert_not_called()

    # 3) 在探索副本内仅关闭经验100% -> 探索副本可见经验100%，就地关闭
    bot.detect_current_scene.return_value = (Scene.EXPLORATION_STAGE, None)
    r3 = mgr.sync_for_task(bot, [BonusType.COIN_100], task_kind="exploration")
    assert r3.success
    assert calls[-1] == (Scene.EXPLORATION_STAGE, (), (BonusType.EXP_100,))
    bot.navigate_to.assert_not_called()

    # 4) 在探索副本内想开启御魂加成（探索副本不可见御魂）-> 导航回庭院切换
    r4 = mgr.sync_for_task(bot, [BonusType.SOUL, BonusType.COIN_100], task_kind="soul_zone")
    assert r4.success
    assert calls[-1] == (Scene.COURTYARD, (BonusType.SOUL,), ())
    bot.navigate_to.assert_called_once_with(Scene.COURTYARD)

    # 5) 在结界突破主界面想关闭御魂 -> 无加成入口，导航回庭院
    bot.navigate_to.reset_mock()
    bot.detect_current_scene.return_value = (Scene.REALM_RAID, None)
    r5 = mgr.sync_for_task(bot, [BonusType.COIN_100], task_kind="realm_raid")
    assert r5.success
    assert calls[-1] == (Scene.COURTYARD, (), (BonusType.SOUL,))
    bot.navigate_to.assert_called_once_with(Scene.COURTYARD)


def test_bonus_manager_runtime_missing_falls_back_to_courtyard() -> None:
    calls: list[tuple[Scene, tuple[BonusType, ...], tuple[BonusType, ...]]] = []

    def fake_apply(bot, scene, *, turn_on=(), turn_off=(), action_retries=3):
        on_t = normalize_bonuses(turn_on)
        off_t = normalize_bonuses(turn_off)
        calls.append((scene, on_t, off_t))
        if scene is Scene.SOUL_ZONE_DETAIL:
            # 模拟实机弹窗临时未识别到御魂行
            return BonusApplyResult(
                success=False,
                scene=scene,
                missing=(BonusType.SOUL,),
            )
        return BonusApplyResult(
            success=True,
            scene=scene,
            turned_on=on_t,
            turned_off=off_t,
            observed_on=on_t,
            observed_all=tuple(set(on_t) | set(off_t)),
        )

    bot = MagicMock()
    bot.detect_current_scene.return_value = (Scene.SOUL_ZONE_DETAIL, None)
    bot.navigate_to.return_value = True
    mgr = BonusManager(apply_fn=fake_apply)

    res = mgr.sync_for_task(bot, [BonusType.SOUL], task_kind="soul_zone")
    assert res.success is True
    assert calls == [
        (Scene.SOUL_ZONE_DETAIL, (BonusType.SOUL,), ()),
        (Scene.COURTYARD, (BonusType.SOUL,), ()),
    ]
    bot.navigate_to.assert_called_once_with(Scene.COURTYARD)
    assert mgr.active_bonuses == (BonusType.SOUL,)


def test_bonus_dismiss_uses_scene_safe_point(monkeypatch) -> None:
    from onmyoji.tasks import bonus as bonus_mod
    from onmyoji.tasks.bonus import BONUS_DISMISS_POINTS, _dismiss_bonus_popup

    bot = MagicMock()
    bot.capturer.capture.return_value = np.zeros((900, 1600, 3), dtype=np.uint8)
    states = [True, False]
    monkeypatch.setattr(bonus_mod, "is_bonus_popup_open", lambda _img: states.pop(0) if states else False)

    _dismiss_bonus_popup(bot, scene=Scene.SOUL_ZONE_DETAIL, sleep_fn=lambda _: None)
    bot.controller.click.assert_called_once()
    clicked_pt = bot.controller.click.call_args.args[0]
    assert clicked_pt == BONUS_DISMISS_POINTS[Scene.SOUL_ZONE_DETAIL]
    assert clicked_pt.x >= 1200  # 远离左侧玖层


# ---------------------------------------------------------------------------
# 10. Coin 50% bonus, popup scrolling & graceful missing-bonus continuation
# ---------------------------------------------------------------------------
def test_coin50_aliases_ordering_and_description_matching() -> None:
    from onmyoji.tasks.bonus import _match_bonus_description

    assert normalize_bonus("coin50") is BonusType.COIN_50
    assert normalize_bonus("coin_50") is BonusType.COIN_50
    assert normalize_bonus("gold50") is BonusType.COIN_50
    assert normalize_bonus("金币50%") is BonusType.COIN_50
    assert normalize_bonus("金币50%加成") is BonusType.COIN_50
    assert normalize_bonus("coin100") is BonusType.COIN_100

    res = normalize_bonuses(["exp50", "coin100", "coin50", "soul"])
    assert res == (
        BonusType.SOUL,
        BonusType.COIN_50,
        BonusType.COIN_100,
        BonusType.EXP_50,
    )
    assert format_bonuses(res) == "御魂+金币50%+金币100%+经验50%"

    assert _match_bonus_description("战斗胜利获得的金币增加50%") is BonusType.COIN_50
    assert _match_bonus_description("战斗胜利获得的金币增加100%") is BonusType.COIN_100
    assert _match_bonus_description("战斗胜利获得的经验增加50%") is BonusType.EXP_50
    assert _match_bonus_description("战斗胜利获得的经验增加100%") is BonusType.EXP_100


def test_apply_bonus_changes_scrolls_for_bottom_row_and_skips_missing(monkeypatch, caplog) -> None:
    from onmyoji.tasks import bonus as bonus_mod
    from onmyoji.tasks.bonus import (
        BONUS_BAR_HALF_H,
        BONUS_BAR_X_END,
        BONUS_BAR_X_START,
        BONUS_SCROLL_END,
        BONUS_SCROLL_START,
        BonusRow,
        apply_bonus_changes,
    )

    state = {"scrolled": False, "exp50_on": False}

    def make_frame() -> np.ndarray:
        img = np.full((900, 1600, 3), (48, 50, 140), dtype=np.uint8)
        if state["scrolled"] and state["exp50_on"]:
            y0 = 584 - BONUS_BAR_HALF_H
            y1 = 584 + BONUS_BAR_HALF_H
            img[y0:y1, BONUS_BAR_X_START:BONUS_BAR_X_END] = (28, 134, 179)
        return img

    def fake_parse(_img):
        if not state["scrolled"]:
            # 模拟 6 项加成未滚动：EXP_50 被底部云纹遮挡在 y=623，AWAKENING 缺失
            return [
                BonusRow(BonusType.SOUL, 206, False),
                BonusRow(BonusType.COIN_50, 290, False),
                BonusRow(BonusType.COIN_100, 376, False),
                BonusRow(BonusType.EXP_100, 458, False),
                BonusRow(BonusType.EXP_50, 623, state["exp50_on"]),
            ]
        return [
            BonusRow(BonusType.SOUL, 166, False),
            BonusRow(BonusType.COIN_50, 250, False),
            BonusRow(BonusType.COIN_100, 336, False),
            BonusRow(BonusType.EXP_100, 418, False),
            BonusRow(BonusType.EXP_50, 584, state["exp50_on"]),
        ]

    bot = MagicMock()
    bot.capturer.capture.side_effect = lambda: make_frame()

    def fake_swipe(start, end):
        assert start == BONUS_SCROLL_START
        assert end == BONUS_SCROLL_END
        state["scrolled"] = True

    def fake_click(pt, _size):
        # 必须滚动后再点击露出后的 y=584，而非被遮挡的 y=623
        if pt.y == 584:
            state["exp50_on"] = True

    bot.controller.swipe.side_effect = fake_swipe
    bot.controller.click.side_effect = fake_click

    monkeypatch.setattr(bonus_mod, "parse_bonus_popup", fake_parse)
    monkeypatch.setattr(bonus_mod, "_dismiss_bonus_popup", lambda *a, **kw: None)

    with caplog.at_level("WARNING", logger="tasks.bonus"):
        res = apply_bonus_changes(
            bot,
            Scene.COURTYARD,
            turn_on=[BonusType.AWAKENING, BonusType.EXP_50],
            sleep_fn=lambda _: None,
            max_scrolls=2,
        )

    assert state["scrolled"] is True
    assert state["exp50_on"] is True
    assert res.turned_on == (BonusType.EXP_50,)
    assert res.missing == (BonusType.AWAKENING,)
    assert res.success is False  # apply_bonus_changes 如实上报缺失，由 BonusManager 决定兜底/忽略
    assert any("未找到「觉醒」" in rec.message for rec in caplog.records)


def test_bonus_manager_warns_and_continues_when_selected_bonus_missing(caplog) -> None:
    calls: list[tuple[Scene, tuple[BonusType, ...], tuple[BonusType, ...]]] = []

    def fake_apply(bot, scene, *, turn_on=(), turn_off=(), action_retries=3):
        on_t = normalize_bonuses(turn_on)
        off_t = normalize_bonuses(turn_off)
        calls.append((scene, on_t, off_t))
        # 模拟账号没有 COIN_50，但有 COIN_100 和 EXP_100
        available = {BonusType.COIN_100, BonusType.EXP_100}
        missing = tuple(b for b in on_t if b not in available)
        turned_on = tuple(b for b in on_t if b in available)
        turned_off = tuple(b for b in off_t if b in available)
        missing_off = tuple(b for b in off_t if b not in available)
        all_missing = tuple(dict.fromkeys(missing + missing_off))
        return BonusApplyResult(
            success=not all_missing,
            scene=scene,
            turned_on=turned_on,
            turned_off=turned_off,
            missing=all_missing,
            observed_on=turned_on,
            observed_all=tuple(available),
        )

    bot = MagicMock()
    bot.detect_current_scene.return_value = (Scene.COURTYARD, None)
    bot.navigate_to.return_value = True

    mgr = BonusManager(apply_fn=fake_apply)

    with caplog.at_level("WARNING", logger="tasks.bonus"):
        # 任务 1：同时请求 COIN_50（账号没有）+ EXP_100（账号有）
        r1 = mgr.sync_for_task(
            bot,
            [BonusType.COIN_50, BonusType.EXP_100],
            task_kind="exploration",
        )
        assert r1.success is True
        assert r1.missing == (BonusType.COIN_50,)
        assert mgr.active_bonuses == (BonusType.EXP_100,)
        assert mgr.unavailable_bonuses == (BonusType.COIN_50,)
        assert len(calls) == 1
        assert any("金币50%" in rec.message for rec in caplog.records)

        # 任务 2：再次请求相同组合 -> 已知 COIN_50 缺失且 EXP_100 已开启，0 次弹窗调用直接继续
        r2 = mgr.sync_for_task(
            bot,
            [BonusType.COIN_50, BonusType.EXP_100],
            task_kind="exploration",
        )
        assert r2.success is True
        assert r2.missing == (BonusType.COIN_50,)
        assert len(calls) == 1

    # 清理时只关闭实际开启的 EXP_100，并清空 unavailable 缓存
    rc = mgr.cleanup(bot)
    assert rc.success is True
    assert calls[-1] == (Scene.COURTYARD, (), (BonusType.EXP_100,))
    assert mgr.active_bonuses == ()
    assert mgr.unavailable_bonuses == ()


