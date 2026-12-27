from __future__ import annotations

from pathlib import Path
import random
from typing import Any, Optional

import cv2
import numpy as np
import pytest

from onmyoji.bot import Bot
from onmyoji.dsl import (
    ScriptInterpreter,
    config_to_dsl_call,
    get_completions,
    load_builtin_script,
    validate_script,
)
from onmyoji.tasks.awakening_zone import (
    AWAKENING_STAGES,
    AwakeningDungeon,
    AwakeningZoneConfig,
    AwakeningZoneRunner,
    AwakeningZoneStats,
    AwakeningZoneStopReason,
    detect_active_awakening_dungeon,
    normalize_awakening_dungeon,
    normalize_awakening_stage,
    scan_visible_awakening_stages,
    stamina_cost_for_awakening_stage,
)
from onmyoji.tasks.battle_preset import BATTLE_PRESET_LAYOUTS
from onmyoji.tasks.bonus import (
    AWAKENING_ZONE_PREPARE_BONUSES,
    BONUS_DISMISS_POINTS,
    BONUS_ENTRY_BUTTONS,
    SCENE_VISIBLE_BONUSES,
    TASK_PREPARE_VISIBLE_BONUSES,
    BonusType,
)
from onmyoji.tui.queue_store import QueueStore
from onmyoji.tui.runner import (
    ConfigMode,
    ExecutionController,
    QueuedTask,
    QueueExecutor,
    TaskStatus,
    TaskType,
    build_default_awakening_zone_config,
)
from onmyoji.types.scene import Scene, SceneElement
from onmyoji.types.types import Point, Size


def test_real_screenshots_scene_and_stage_detection() -> None:
    """验证觉醒之塔总览页、觉醒详情页（上/下滚动）的真实截图场景、页签与层数识别。"""
    tower_img = cv2.imread("captures/snap_20261227_195007_736.png")
    detail_top = cv2.imread("captures/snap_20261227_195011_282.png")
    detail_bot = cv2.imread("captures/snap_20261227_195015_431.png")
    map_img = cv2.imread("captures/snap_20261227_195001_902.png")
    if not all(img is not None for img in (tower_img, detail_top, detail_bot, map_img)):
        pytest.skip("缺少 captures/ 觉醒副本临时截图")

    def _detect(frame: np.ndarray) -> Scene:
        class _Cap:
            def capture(self) -> np.ndarray:
                return frame

        class _Ctrl:
            def click(self, x: Point, area: Size) -> Point:
                return x

        return Bot(_Cap(), _Ctrl()).detect_current_scene()[0]  # type: ignore[arg-type]

    assert _detect(tower_img) == Scene.AWAKENING_ZONE
    assert _detect(detail_top) == Scene.AWAKENING_ZONE_DETAIL
    assert _detect(detail_bot) == Scene.AWAKENING_ZONE_DETAIL
    assert _detect(map_img) == Scene.EXPLORATION_MAP

    assert detect_active_awakening_dungeon(detail_top) == AwakeningDungeon.FIRE
    assert detect_active_awakening_dungeon(detail_bot) == AwakeningDungeon.FIRE

    top_stages = [name for name, _ in scan_visible_awakening_stages(detail_top)]
    bot_stages = [name for name, _ in scan_visible_awakening_stages(detail_bot)]
    assert "壹层" in top_stages
    assert "拾层" in bot_stages


def test_normalization_and_metadata() -> None:
    assert normalize_awakening_dungeon("fire") == AwakeningDungeon.FIRE
    assert normalize_awakening_dungeon("火麒麟") == AwakeningDungeon.FIRE
    assert normalize_awakening_dungeon("风") == AwakeningDungeon.WIND
    assert normalize_awakening_dungeon("水灵鲤") == AwakeningDungeon.WATER
    assert normalize_awakening_dungeon("天雷鼓") == AwakeningDungeon.THUNDER
    assert normalize_awakening_stage("10") == "拾层"
    assert normalize_awakening_stage("十层") == "拾层"
    assert normalize_awakening_stage("7层") == "柒层"
    assert normalize_awakening_stage("") == "拾层"
    assert stamina_cost_for_awakening_stage("拾层") == 6
    assert len(AWAKENING_STAGES) == 10

    assert Scene.AWAKENING_ZONE_DETAIL in BATTLE_PRESET_LAYOUTS
    assert Scene.AWAKENING_ZONE_DETAIL in SCENE_VISIBLE_BONUSES
    assert Scene.AWAKENING_ZONE_DETAIL in BONUS_ENTRY_BUTTONS
    assert Scene.AWAKENING_ZONE_DETAIL in BONUS_DISMISS_POINTS
    assert TASK_PREPARE_VISIBLE_BONUSES["awakening_zone"] == AWAKENING_ZONE_PREPARE_BONUSES
    assert BonusType.AWAKENING in AWAKENING_ZONE_PREPARE_BONUSES


class _FakeController:
    def __init__(self) -> None:
        self.clicks: list[Point] = []
        self.swipes: list[tuple[Point, Point]] = []

    def click(self, pt: Point, area: Optional[Size] = None) -> Point:
        self.clicks.append(pt)
        return pt

    def swipe(self, start: Point, end: Point, duration: float = 0.35) -> None:
        self.swipes.append((start, end))


class _FakeAwakeningBot:
    def __init__(
        self,
        *,
        initial_scene: Scene = Scene.AWAKENING_ZONE,
        stamina: int = 100,
        active_dungeon: AwakeningDungeon = AwakeningDungeon.FIRE,
        team_unlocked: bool = True,
    ) -> None:
        self.controller = _FakeController()
        self.scene = initial_scene
        self.stamina = stamina
        self.active_dungeon = active_dungeon
        self.team_unlocked = team_unlocked
        self.stage_scroll_offset = 0
        self.battle_ticks = 0
        self.challenge_clicks = 0
        self._frame = np.zeros((900, 1600, 3), dtype=np.uint8)

    def detect_current_scene(self) -> tuple[Scene, np.ndarray]:
        if self.scene == Scene.BATTLE_RUNNING:
            self.battle_ticks += 1
            if self.battle_ticks >= 2:
                self.scene = Scene.AWAKENING_ZONE_DETAIL
                self.stamina = max(0, self.stamina - 6)
        return self.scene, self._frame

    def exists_scene_element(
        self,
        element: SceneElement,
        text: Optional[str] = None,
        is_precise: bool = True,
        screen: Optional[np.ndarray] = None,
    ) -> bool:
        if element == SceneElement.ICON_SOUL_TEAM_UNLOCKED:
            return self.team_unlocked
        if element == SceneElement.BTN_BATTLE_PREPARE:
            return False
        if element == SceneElement.BTN_BATTLE_RETRY_CANCEL:
            return False
        return False

    def click_scene_element(
        self,
        element: SceneElement,
        text: Optional[str] = None,
        is_precise: bool = True,
        screen: Optional[np.ndarray] = None,
    ) -> Point:
        if element == SceneElement.ICON_SOUL_TEAM_UNLOCKED:
            self.team_unlocked = False
            return Point(850, 718)
        if element == SceneElement.BTN_CHALLENGE:
            self.challenge_clicks += 1
            self.battle_ticks = 0
            self.scene = Scene.BATTLE_RUNNING
            return Point(1432, 742)
        return Point(0, 0)

    def get_current_text_on_scene_element(
        self, element: SceneElement, screen: Optional[np.ndarray] = None
    ) -> Optional[str]:
        if element == SceneElement.OCR_AWAKENING_STAMINA:
            return f"{self.stamina}/100"
        if element == SceneElement.OCR_BATTLE_AUTO and self.scene == Scene.BATTLE_RUNNING:
            return "自动"
        return None


def test_awakening_zone_runner_full_flow_and_limits() -> None:
    """测试从总览进入详情、切麒麟、滑选层数、锁阵容、循环挑战与达场数上限停止。"""
    bot = _FakeAwakeningBot(
        initial_scene=Scene.AWAKENING_ZONE,
        stamina=60,
        active_dungeon=AwakeningDungeon.FIRE,
        team_unlocked=True,
    )

    orig_click = bot.controller.click
    orig_swipe = bot.controller.swipe

    def _on_click(pt: Point, area: Optional[Size] = None) -> Point:
        res = orig_click(pt, area)
        if bot.scene == Scene.AWAKENING_ZONE:
            bot.scene = Scene.AWAKENING_ZONE_DETAIL
        elif bot.scene == Scene.AWAKENING_ZONE_DETAIL and pt.x < 90:
            # 切换麒麟页签
            if pt.y < 300:
                bot.active_dungeon = AwakeningDungeon.FIRE
            elif pt.y < 500:
                bot.active_dungeon = AwakeningDungeon.WIND
            elif pt.y < 680:
                bot.active_dungeon = AwakeningDungeon.WATER
            else:
                bot.active_dungeon = AwakeningDungeon.THUNDER
        return res

    def _on_swipe(start: Point, end: Point, duration: float = 0.35) -> None:
        orig_swipe(start, end, duration)
        if end.y < start.y:
            bot.stage_scroll_offset = 1
        else:
            bot.stage_scroll_offset = 0

    bot.controller.click = _on_click  # type: ignore[method-assign]
    bot.controller.swipe = _on_swipe  # type: ignore[method-assign]

    def _scan(_screen: np.ndarray) -> list[tuple[str, Point]]:
        if bot.stage_scroll_offset == 0:
            return [("壹层", Point(200, 150)), ("贰层", Point(200, 260))]
        return [("玖层", Point(200, 620)), ("拾层", Point(200, 740))]

    clock = {"t": 0.0}

    def _sleep(sec: float) -> None:
        clock["t"] += max(0.01, sec)

    cfg = AwakeningZoneConfig(
        dungeon=AwakeningDungeon.WATER,
        stage="拾层",
        max_battles=3,
        poll_interval=0.01,
        action_delay_range=(0.0, 0.0),
        settle_delay_range=(0.0, 0.0),
    )
    runner = AwakeningZoneRunner(
        bot,  # type: ignore[arg-type]
        cfg,
        sleep_fn=_sleep,
        time_fn=lambda: clock["t"],
        rng=random.Random(42),
        stage_scanner=_scan,
        dungeon_detector=lambda _s: bot.active_dungeon,
    )
    stats = runner.run()
    assert stats.stop_reason == AwakeningZoneStopReason.MAX_BATTLES_REACHED
    assert stats.battles_completed == 3
    assert stats.stamina_consumed == 18
    assert bot.active_dungeon == AwakeningDungeon.WATER
    assert bot.team_unlocked is False
    assert len(bot.controller.swipes) >= 1


def test_awakening_zone_dsl_and_queue_persistence(tmp_path: Path) -> None:
    """验证觉醒材料内置脚本、DSL 解释器、补全以及队列持久化与执行器联动。"""
    builtin = load_builtin_script("awakening_zone")
    validate_script(builtin.code)

    cfg = build_default_awakening_zone_config(
        dungeon=AwakeningDungeon.THUNDER,
        stage="拾层",
        max_battles=15,
        max_stamina_consume=90,
        preset_team="觉醒/雷麒麟",
        bonuses=(BonusType.AWAKENING, BonusType.EXP_100),
    )
    dsl_name, params = config_to_dsl_call(cfg)
    assert dsl_name == "awakening_zone"
    assert params["dungeon"] == "thunder"
    assert params["stage"] == "拾层"
    assert params["max_battles"] == 15
    assert params["max_stamina"] == 90
    assert params["preset_team"] == "觉醒/雷麒麟"
    assert params["bonuses"] == ["awakening", "exp_100"]

    received: list[AwakeningZoneConfig] = []

    def _run_awk(c: AwakeningZoneConfig) -> AwakeningZoneStats:
        received.append(c)
        return AwakeningZoneStats(
            dungeon=c.dungeon,
            stage=c.resolved_stage,
            battles_completed=2,
            stamina_consumed=12,
            last_stamina=88,
            stopped_scene=Scene.AWAKENING_ZONE_DETAIL,
            stop_reason=AwakeningZoneStopReason.MAX_BATTLES_REACHED,
        )

    interp = ScriptInterpreter(
        run_exploration=lambda _c: None,  # type: ignore[arg-type, return-value]
        run_realm_raid=lambda _c: None,  # type: ignore[arg-type, return-value]
        run_awakening_zone=_run_awk,
    )
    state = interp.execute(builtin.code, params=params)
    assert len(received) == 1
    assert received[0].dungeon == AwakeningDungeon.THUNDER
    assert received[0].resolved_stage == "拾层"
    assert received[0].bonuses == (BonusType.AWAKENING, BonusType.EXP_100)
    assert state.total_battles == 2
    assert state.stamina_consumed == 12

    # 补全引擎覆盖 awakening_zone.
    _, items = get_completions("awakening_zone.", 0, len("awakening_zone."), explicit=True)
    labels = {it.label for it in items}
    assert {"run", "run_when", "run_until", "run_while", "preset"} <= labels

    # QueueStore 持久化往返
    store = QueueStore(tmp_path / "queue.json")
    task = QueuedTask(
        task_type=TaskType.AWAKENING_ZONE,
        config=cfg,
        config_mode=ConfigMode.SIMPLE,
    )
    assert "雷麒麟·拾层" in task.config_summary()
    assert "15场" in task.config_summary()
    store.save([task], return_to_courtyard=False)
    loaded, ret = store.load()
    assert ret is False
    assert len(loaded) == 1
    assert loaded[0].task_type is TaskType.AWAKENING_ZONE
    assert isinstance(loaded[0].config, AwakeningZoneConfig)
    assert loaded[0].config.dungeon == AwakeningDungeon.THUNDER
    assert loaded[0].config.bonuses == (BonusType.AWAKENING, BonusType.EXP_100)

    # QueueExecutor 执行觉醒材料任务
    class _StubBot:
        def detect_current_scene(self) -> tuple[Scene, np.ndarray]:
            return Scene.AWAKENING_ZONE, np.zeros((10, 10, 3), dtype=np.uint8)

        def navigate_to(self, _target: Scene) -> None:
            return None

    class _StubRunner:
        def __init__(self, _bot: Any, run_cfg: AwakeningZoneConfig, **_kw: Any) -> None:
            self.cfg = run_cfg
            self.stats = AwakeningZoneStats(
                dungeon=run_cfg.dungeon,
                stage=run_cfg.resolved_stage,
                battles_completed=4,
                stamina_consumed=24,
                last_stamina=120,
                stopped_scene=Scene.AWAKENING_ZONE_DETAIL,
                stop_reason=AwakeningZoneStopReason.MAX_BATTLES_REACHED,
            )

        def run(self) -> AwakeningZoneStats:
            return self.stats

    exec_task = QueuedTask(
        task_type=TaskType.AWAKENING_ZONE,
        config=build_default_awakening_zone_config(
            dungeon=AwakeningDungeon.WIND,
            stage="玖层",
            max_battles=4,
        ),
    )
    executor = QueueExecutor(
        bot_factory=lambda: _StubBot(),  # type: ignore[arg-type, return-value]
        controller=ExecutionController(),
        awakening_zone_runner_factory=_StubRunner,
        return_to_courtyard_on_finish=False,
    )
    snap = executor.run_queue([exec_task])
    assert exec_task.status is TaskStatus.COMPLETED
    assert exec_task.result_summary == "4战/体力-24"
    assert snap.total_battles == 4
    assert snap.stamina_consumed == 24


def test_tui_awakening_zone_form_and_submission(tmp_path: Path) -> None:
    """验证 TUI 中觉醒材料表单切换、选项读取与队列任务创建。"""
    import asyncio
    from textual.containers import Vertical
    from textual.widgets import Checkbox, Input, Select
    from onmyoji.tui.app import OnmyojiTUI

    async def _run() -> None:
        app = OnmyojiTUI(
            log_file=None,
            scripts_file=tmp_path / "scripts.json",
            queue_file=tmp_path / "queue.json",
        )
        async with app.run_test() as pilot:
            app.query_one("#select-task-type", Select).value = TaskType.AWAKENING_ZONE.value
            await pilot.pause()

            form = app.query_one("#form-awakening-zone", Vertical)
            assert not form.has_class("hidden")

            app.query_one("#awakening-dungeon", Select).value = AwakeningDungeon.WATER.value
            app.query_one("#awakening-stage", Select).value = "玖层"
            app.query_one("#awakening-max-battles", Input).value = "12"
            app.query_one("#awakening-max-stamina", Input).value = "72"
            app.query_one("#awakening-preset-team", Input).value = "觉醒/水麒麟"
            app.query_one("#awakening-bonus-awakening", Checkbox).value = True
            await pilot.pause()

            task = app._build_task_from_form()
            assert task.task_type is TaskType.AWAKENING_ZONE
            assert isinstance(task.config, AwakeningZoneConfig)
            assert task.config.dungeon == AwakeningDungeon.WATER
            assert task.config.resolved_stage == "玖层"
            assert task.config.max_battles == 12
            assert task.config.max_stamina_consume == 72
            assert task.config.preset_team == "觉醒/水麒麟"
            assert task.config.bonuses == (BonusType.AWAKENING,)

    asyncio.run(_run())


def test_battle_auto_ignores_transient_manual_and_retries_persistent_manual() -> None:
    """验证战斗开场瞬态「手动」不误点，且持续「手动」点击时基于实时画面并在未生效时重试。"""

    class _AutoModeBot:
        def __init__(self, script: list[tuple[Scene, Optional[str]]]) -> None:
            self.controller = _FakeController()
            self._script = list(script)
            self._idx = 0
            self.auto_clicks: list[dict[str, Any]] = []
            self._frame = np.zeros((900, 1600, 3), dtype=np.uint8)

        def detect_current_scene(self) -> tuple[Scene, np.ndarray]:
            pos = min(self._idx, len(self._script) - 1)
            self._idx += 1
            return self._script[pos][0], self._frame

        def exists_scene_element(
            self,
            element: SceneElement,
            text: Optional[str] = None,
            is_precise: bool = True,
            screen: Optional[np.ndarray] = None,
        ) -> bool:
            return False

        def get_current_text_on_scene_element(
            self, element: SceneElement, screen: Optional[np.ndarray] = None
        ) -> Optional[str]:
            if element == SceneElement.OCR_BATTLE_AUTO:
                pos = max(0, min(self._idx - 1, len(self._script) - 1))
                return self._script[pos][1]
            return None

        def click_scene_element(
            self,
            element: SceneElement,
            text: Optional[str] = None,
            is_precise: bool = True,
            screen: Optional[np.ndarray] = None,
        ) -> Point:
            self.auto_clicks.append(
                {
                    "element": element,
                    "text": text,
                    "screen": screen,
                }
            )
            return Point(78, 830)

    cfg = AwakeningZoneConfig(
        poll_interval=0.01,
        action_delay_range=(0.0, 0.0),
        settle_delay_range=(0.0, 0.0),
    )

    # 1. 开场瞬态出现 1 帧「手动」，下一帧游戏已自动切为「自动」-> 严禁误点
    bot_transient = _AutoModeBot(
        [
            (Scene.UNKNOWN, "手动"),
            (Scene.UNKNOWN, "自动"),
            (Scene.AWAKENING_ZONE_DETAIL, None),
        ]
    )
    runner1 = AwakeningZoneRunner(
        bot_transient,  # type: ignore[arg-type]
        cfg,
        sleep_fn=lambda _: None,
    )
    end_scene, won = runner1._handle_battle()
    assert end_scene == Scene.AWAKENING_ZONE_DETAIL
    assert won is True
    assert bot_transient.auto_clicks == []

    # 2. 持续「手动」且第一次点击未生效（仍连续读到「手动」）-> 必须重试点击，且不得复用旧帧 screen
    bot_persistent = _AutoModeBot(
        [
            (Scene.UNKNOWN, "手动"),
            (Scene.UNKNOWN, "手动"),  # 触发第 1 次点击
            (Scene.UNKNOWN, "手动"),
            (Scene.UNKNOWN, "手动"),  # 第 1 次未生效，触发第 2 次重试
            (Scene.UNKNOWN, "自动"),
            (Scene.AWAKENING_ZONE_DETAIL, None),
        ]
    )
    runner2 = AwakeningZoneRunner(
        bot_persistent,  # type: ignore[arg-type]
        cfg,
        sleep_fn=lambda _: None,
    )
    end_scene, won = runner2._handle_battle()
    assert end_scene == Scene.AWAKENING_ZONE_DETAIL
    assert won is True
    assert len(bot_persistent.auto_clicks) == 2
    assert all(c["element"] == SceneElement.OCR_BATTLE_AUTO for c in bot_persistent.auto_clicks)
    assert all(c["text"] == "手动" for c in bot_persistent.auto_clicks)
    assert all(c["screen"] is None for c in bot_persistent.auto_clicks)


