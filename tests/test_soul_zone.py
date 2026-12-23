"""御魂副本（八岐大蛇 / 业原火 / 日轮之陨 / 永生之海）识别、执行器、TUI 与 DSL 回归测试。"""

from __future__ import annotations

import asyncio
from pathlib import Path
import random
from typing import Any, Optional

import cv2
import numpy as np
import pytest
from textual.widgets import Checkbox, Input, Select

from onmyoji.bot import Bot
from onmyoji.dsl import (
    ScriptInterpreter,
    ScriptSyntaxError,
    get_completions,
    validate_script,
)
from onmyoji.tasks import (
    ExplorationStats,
    RealmRaidStats,
    SoulDungeon,
    SoulZoneConfig,
    SoulZoneRunner,
    SoulZoneStats,
    SoulZoneStopReason,
    detect_active_soul_dungeon,
    normalize_soul_dungeon,
    normalize_soul_stage,
    parse_soul_storage,
    parse_sougenbi_ticket_count,
    scan_visible_soul_stages,
    stamina_cost_for_stage,
)
from onmyoji.tui.app import OnmyojiTUI
from onmyoji.tui.queue_store import QueueStore
from onmyoji.tui.runner import (
    ConfigMode,
    ExecutionController,
    QueuedTask,
    QueueExecutor,
    TaskStatus,
    TaskType,
    build_default_soul_zone_config,
)
from onmyoji.types.scene import Scene, SceneElement
from onmyoji.types.types import Point, Size


CAPTURES_DIR = Path(__file__).resolve().parents[1] / "captures"
CAP_OVERVIEW = CAPTURES_DIR / "snap_20261222_000628_545.png"
CAP_OROCHI = CAPTURES_DIR / "snap_20261222_000613_164.png"
CAP_SOUGENBI = CAPTURES_DIR / "snap_20261222_000616_849.png"
CAP_HIMIKO = CAPTURES_DIR / "snap_20261222_000620_678.png"
CAP_SEA = CAPTURES_DIR / "snap_20261222_000623_576.png"

_ALL_CAPTURES_EXIST = all(
    p.exists() for p in (CAP_OVERVIEW, CAP_OROCHI, CAP_SOUGENBI, CAP_HIMIKO, CAP_SEA)
)


class _DummyCapturer:
    def __init__(self, image: np.ndarray) -> None:
        self._image = image

    def capture(self) -> np.ndarray:
        return self._image


class _DummyController:
    def __init__(self) -> None:
        self.clicks: list[Point] = []
        self.swipes: list[tuple[Point, Point]] = []

    def click(self, point: Point, area: Optional[Size] = None) -> None:
        self.clicks.append(point)

    def swipe(self, start: Point, end: Point, duration: float = 0.3) -> None:
        self.swipes.append((start, end))


class _FakeSoulBot:
    """可控脚本化假 Bot，用于测试 SoulZoneRunner 状态机。"""

    def __init__(
        self,
        *,
        initial_scene: Scene = Scene.SOUL_ZONE,
        active_dungeon: SoulDungeon = SoulDungeon.OROCHI,
        team_unlocked: bool = True,
        stamina: Optional[int] = 100,
        storage: Optional[str] = "3652/8000",
        battle_frames: Optional[list[tuple[Scene, Optional[str]]]] = None,
    ) -> None:
        self.scene = initial_scene
        self.active_dungeon = active_dungeon
        self.team_unlocked = team_unlocked
        self.stamina = stamina
        self.storage = storage
        self.controller = _DummyController()
        self.clicked_elements: list[SceneElement] = []
        self._pending_frames: list[tuple[Scene, Optional[str]]] = []
        self._battle_template = (
            list(battle_frames)
            if battle_frames is not None
            else [
                (Scene.UNKNOWN, "自动"),
                (Scene.UNKNOWN, None),
                (Scene.UNKNOWN, None),
                (Scene.SOUL_ZONE_DETAIL, None),
            ]
        )
        self._cur_auto_text: Optional[str] = None
        self._dummy_screen = np.zeros((900, 1600, 3), dtype=np.uint8)
        self.navigated_to: list[Scene] = []

    def navigate_to(self, target: Scene) -> None:
        self.navigated_to.append(target)
        self.scene = target

    def detect_current_scene(self) -> tuple[Scene, np.ndarray]:
        if self._pending_frames:
            self.scene, self._cur_auto_text = self._pending_frames.pop(0)
        else:
            self._cur_auto_text = None
        return self.scene, self._dummy_screen

    def exists_scene_element(
        self,
        element: SceneElement,
        *,
        text: Optional[str] = None,
        is_precise: bool = True,
    ) -> bool:
        if element is SceneElement.ICON_SOUL_TEAM_UNLOCKED:
            return self.team_unlocked
        return False

    def click_scene_element(
        self,
        element: SceneElement,
        *,
        text: Optional[str] = None,
        is_precise: bool = True,
    ) -> Point:
        self.clicked_elements.append(element)
        if element is SceneElement.ICON_SOUL_TEAM_UNLOCKED:
            self.team_unlocked = False
            return Point(893, 836)
        if element is SceneElement.BTN_CHALLENGE:
            self._pending_frames.extend(self._battle_template)
            if self.stamina is not None:
                self.stamina = max(0, self.stamina - 12)
            return Point(1428, 741)
        return Point(800, 450)

    def get_current_text_on_scene_element(
        self, element: SceneElement
    ) -> Optional[str]:
        if element is SceneElement.OCR_STAMINA:
            return str(self.stamina) if self.stamina is not None else None
        if element is SceneElement.OCR_SOUL_STORAGE:
            return self.storage
        if element is SceneElement.OCR_BATTLE_AUTO:
            return self._cur_auto_text
        return None


# ---------------------------------------------------------------------------
# 1. 辅助函数单元测试
# ---------------------------------------------------------------------------


def test_normalize_helpers_and_stamina_cost() -> None:
    assert normalize_soul_dungeon("orochi") is SoulDungeon.OROCHI
    assert normalize_soul_dungeon("八岐大蛇") is SoulDungeon.OROCHI
    assert normalize_soul_dungeon("魂土") is SoulDungeon.OROCHI
    assert normalize_soul_dungeon("业原火") is SoulDungeon.SOUGENBI
    assert normalize_soul_dungeon("卑弥呼") is SoulDungeon.HIMIKO
    assert normalize_soul_dungeon("永生之海") is SoulDungeon.SEA
    with pytest.raises(ValueError):
        normalize_soul_dungeon("unknown_dungeon")

    assert normalize_soul_stage(SoulDungeon.OROCHI, "魂土") == "悲鸣"
    assert normalize_soul_stage(SoulDungeon.OROCHI, "魂王") == "神罚"
    assert normalize_soul_stage(SoulDungeon.OROCHI, "10") == "拾层"
    assert normalize_soul_stage(SoulDungeon.SOUGENBI, "痴") == "痴之阵"
    assert normalize_soul_stage(SoulDungeon.HIMIKO, "4") == "日蚀"
    assert normalize_soul_stage(SoulDungeon.SEA, "") == "肆层"

    assert stamina_cost_for_stage(SoulDungeon.OROCHI, "悲鸣") == 12
    assert stamina_cost_for_stage(SoulDungeon.OROCHI, "神罚") == 12
    assert stamina_cost_for_stage(SoulDungeon.OROCHI, "拾层") == 6
    assert stamina_cost_for_stage(SoulDungeon.SOUGENBI, "痴之阵") == 0
    assert stamina_cost_for_stage(SoulDungeon.HIMIKO, "日蚀") == 6
    assert stamina_cost_for_stage(SoulDungeon.SEA, "肆层") == 18

    assert parse_soul_storage("3652/8000") == (3652, 8000)
    assert parse_soul_storage("8000 / 8000") == (8000, 8000)
    assert parse_soul_storage("8004/8000") == (8004, 8000)
    # 过滤 OCR 截断或数字重复导致的误判（如 '3652/8'、'3652/800'、'33652/8000'）
    assert parse_soul_storage("3652/8") is None
    assert parse_soul_storage("3652/800") is None
    assert parse_soul_storage("33652/8000") is None
    assert parse_soul_storage("invalid") is None


# ---------------------------------------------------------------------------
# 2. 真实 1600x900 截图回归测试
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not _ALL_CAPTURES_EXIST, reason="缺少 captures/ 御魂实机截图")
def test_real_soul_zone_captures_detection_and_ocr() -> None:
    overview = cv2.imread(str(CAP_OVERVIEW))
    orochi = cv2.imread(str(CAP_OROCHI))
    sougenbi = cv2.imread(str(CAP_SOUGENBI))
    himiko = cv2.imread(str(CAP_HIMIKO))
    sea = cv2.imread(str(CAP_SEA))

    # 1) 场景识别（含业原火左移挑战按钮）
    for img, expected_scene in (
        (overview, Scene.SOUL_ZONE),
        (orochi, Scene.SOUL_ZONE_DETAIL),
        (sougenbi, Scene.SOUL_ZONE_DETAIL),
        (himiko, Scene.SOUL_ZONE_DETAIL),
        (sea, Scene.SOUL_ZONE_DETAIL),
    ):
        bot = Bot(_DummyCapturer(img), _DummyController())
        scene, _ = bot.detect_current_scene()
        assert scene == expected_scene

    # 2) 左侧页签高亮副本识别
    assert detect_active_soul_dungeon(overview) is None
    assert detect_active_soul_dungeon(orochi) is SoulDungeon.OROCHI
    assert detect_active_soul_dungeon(sougenbi) is SoulDungeon.SOUGENBI
    assert detect_active_soul_dungeon(himiko) is SoulDungeon.HIMIKO
    assert detect_active_soul_dungeon(sea) is SoulDungeon.SEA

    # 3) 底部固定阵容锁状态识别（八岐大蛇已锁 -> False；业原火/日轮/永生之海未锁 -> True）
    assert not Bot(_DummyCapturer(orochi), _DummyController()).exists_scene_element(
        SceneElement.ICON_SOUL_TEAM_UNLOCKED, screen=orochi
    )
    for unlocked_img in (sougenbi, himiko, sea):
        assert Bot(
            _DummyCapturer(unlocked_img), _DummyController()
        ).exists_scene_element(SceneElement.ICON_SOUL_TEAM_UNLOCKED, screen=unlocked_img)

    # 4) 层数列表 OCR 扫描
    orochi_stages = [name for name, _ in scan_visible_soul_stages(orochi)]
    assert "悲鸣" in orochi_stages and "神罚" in orochi_stages
    sougenbi_stages = [name for name, _ in scan_visible_soul_stages(sougenbi)]
    assert {"贪之阵", "嗔之阵", "痴之阵"}.issubset(set(sougenbi_stages))
    himiko_stages = [name for name, _ in scan_visible_soul_stages(himiko)]
    assert "壹层" in himiko_stages and "日蚀" in himiko_stages
    sea_stages = [name for name, _ in scan_visible_soul_stages(sea)]
    assert "壹层" in sea_stages and "肆层" in sea_stages

    # 5) 业原火顶部卷轴数量读取
    assert parse_sougenbi_ticket_count(sougenbi, "贪之阵") == 3
    assert parse_sougenbi_ticket_count(sougenbi, "嗔之阵") == 7
    assert parse_sougenbi_ticket_count(sougenbi, "痴之阵") == 225

    # 6) 御魂容量 OCR 读取（回归测试：不得被 RapidOCR 拆成 '3652/8' 误判满仓）
    for storage_img in (orochi, himiko):
        bot = Bot(_DummyCapturer(storage_img), _DummyController())
        raw_storage = bot.get_current_text_on_scene_element(
            SceneElement.OCR_SOUL_STORAGE, screen=storage_img
        )
        assert parse_soul_storage(raw_storage) == (3652, 8000)


# ---------------------------------------------------------------------------
# 3. SoulZoneRunner 状态机单元测试
# ---------------------------------------------------------------------------


def test_soul_zone_runner_full_flow_from_overview() -> None:
    bot = _FakeSoulBot(
        initial_scene=Scene.SOUL_ZONE,
        active_dungeon=SoulDungeon.HIMIKO,
        team_unlocked=True,
        stamina=100,
        storage="3652/8000",
    )

    # 模拟点击总览卡片进入详情页、点击页签切换到八岐大蛇
    orig_click = bot.controller.click

    def _on_click(pt: Point, area: Optional[Size] = None) -> None:
        orig_click(pt, area)
        if bot.scene == Scene.SOUL_ZONE:
            bot.scene = Scene.SOUL_ZONE_DETAIL
        elif pt.x < 100 and 115 <= pt.y <= 285:
            bot.active_dungeon = SoulDungeon.OROCHI

    bot.controller.click = _on_click  # type: ignore[method-assign]

    cfg = SoulZoneConfig(
        dungeon=SoulDungeon.OROCHI,
        stage="悲鸣",
        max_battles=2,
        action_delay_range=(0.0, 0.0),
        settle_delay_range=(0.0, 0.0),
        poll_interval=0.0,
    )
    runner = SoulZoneRunner(
        bot,  # type: ignore[arg-type]
        cfg,
        sleep_fn=lambda _: None,
        rng=random.Random(1),
        dungeon_detector=lambda _: bot.active_dungeon,
        stage_scanner=lambda _: [("悲鸣", Point(210, 620)), ("神罚", Point(210, 740))],
    )
    stats = runner.run()

    assert stats.stop_reason is SoulZoneStopReason.MAX_BATTLES_REACHED
    assert stats.battles_completed == 2
    assert stats.stamina_consumed == 24
    assert SceneElement.ICON_SOUL_TEAM_UNLOCKED in bot.clicked_elements
    assert bot.clicked_elements.count(SceneElement.BTN_CHALLENGE) == 2
    assert bot.team_unlocked is False


def test_soul_zone_runner_scrolls_stage_and_stops_on_storage_full() -> None:
    bot = _FakeSoulBot(
        initial_scene=Scene.SOUL_ZONE_DETAIL,
        active_dungeon=SoulDungeon.OROCHI,
        team_unlocked=False,
        stamina=200,
        storage="8000/8000",
    )
    scan_calls = {"n": 0}

    def _scanner(_frame: np.ndarray) -> list[tuple[str, Point]]:
        scan_calls["n"] += 1
        if scan_calls["n"] == 1:
            return [("壹层", Point(210, 200)), ("贰层", Point(210, 320))]
        return [("悲鸣", Point(210, 620))]

    cfg = SoulZoneConfig(
        dungeon=SoulDungeon.OROCHI,
        stage="悲鸣",
        max_battles=10,
        stop_on_storage_full=True,
        action_delay_range=(0.0, 0.0),
        settle_delay_range=(0.0, 0.0),
        poll_interval=0.0,
    )
    runner = SoulZoneRunner(
        bot,  # type: ignore[arg-type]
        cfg,
        sleep_fn=lambda _: None,
        dungeon_detector=lambda _: SoulDungeon.OROCHI,
        stage_scanner=_scanner,
    )
    stats = runner.run()

    assert len(bot.controller.swipes) == 1
    assert stats.stop_reason is SoulZoneStopReason.STORAGE_FULL
    assert stats.battles_completed == 0


def test_soul_zone_runner_sougenbi_stops_on_zero_tickets() -> None:
    bot = _FakeSoulBot(
        initial_scene=Scene.SOUL_ZONE_DETAIL,
        active_dungeon=SoulDungeon.SOUGENBI,
        team_unlocked=False,
    )
    cfg = SoulZoneConfig(
        dungeon=SoulDungeon.SOUGENBI,
        stage="痴之阵",
        max_battles=10,
        action_delay_range=(0.0, 0.0),
        settle_delay_range=(0.0, 0.0),
        poll_interval=0.0,
    )
    runner = SoulZoneRunner(
        bot,  # type: ignore[arg-type]
        cfg,
        sleep_fn=lambda _: None,
        dungeon_detector=lambda _: SoulDungeon.SOUGENBI,
        stage_scanner=lambda _: [("痴之阵", Point(210, 600))],
        ticket_reader=lambda _s, _st: 0,
    )
    stats = runner.run()

    assert stats.stop_reason is SoulZoneStopReason.INSUFFICIENT_TICKETS
    assert stats.battles_completed == 0


# ---------------------------------------------------------------------------
# 4. QueueStore + QueueExecutor + TUI + DSL 集成测试
# ---------------------------------------------------------------------------


def test_soul_zone_queue_store_roundtrip(tmp_path: Path) -> None:
    store = QueueStore(tmp_path / "queue.json")
    cfg = build_default_soul_zone_config(
        dungeon=SoulDungeon.SOUGENBI,
        stage="痴之阵",
        max_battles=15,
        max_stamina_consume=None,
        min_stamina=0,
        stop_on_storage_full=False,
        ensure_team_locked=True,
    )
    task = QueuedTask(
        task_type=TaskType.SOUL_ZONE,
        config=cfg,
        config_mode=ConfigMode.ADVANCED,
    )
    assert "业原火·痴之阵" in task.config_summary()
    assert "15场" in task.config_summary()

    store.save([task], return_to_courtyard=True)
    loaded, ret = store.load()
    assert ret is True
    assert len(loaded) == 1
    assert loaded[0].task_type is TaskType.SOUL_ZONE
    assert isinstance(loaded[0].config, SoulZoneConfig)
    assert loaded[0].config.dungeon is SoulDungeon.SOUGENBI
    assert loaded[0].config.resolved_stage == "痴之阵"
    assert loaded[0].config.max_battles == 15
    assert loaded[0].config_mode is ConfigMode.ADVANCED


def test_soul_zone_queue_executor_runs_and_aggregates_stats() -> None:
    fake_bot = _FakeSoulBot(initial_scene=Scene.COURTYARD)
    ran_configs: list[SoulZoneConfig] = []

    class _FakeSoulRunner:
        def __init__(self, bot: Any, config: SoulZoneConfig, sleep_fn=None) -> None:
            self.config = config
            self.stats = SoulZoneStats(dungeon=config.dungeon, stage=config.resolved_stage)

        def run(self) -> SoulZoneStats:
            ran_configs.append(self.config)
            self.stats.battles_completed = 3
            self.stats.stamina_consumed = 36
            self.stats.last_stamina = 420
            self.stats.stopped_scene = Scene.SOUL_ZONE_DETAIL
            self.stats.stop_reason = SoulZoneStopReason.MAX_BATTLES_REACHED
            return self.stats

    controller = ExecutionController()
    executor = QueueExecutor(
        lambda: fake_bot,  # type: ignore[arg-type]
        controller,
        soul_zone_runner_factory=_FakeSoulRunner,
    )
    task = QueuedTask(
        task_type=TaskType.SOUL_ZONE,
        config=build_default_soul_zone_config(dungeon="orochi", stage="悲鸣", max_battles=3),
    )
    snap = executor.run_queue([task])

    assert fake_bot.navigated_to == [Scene.SOUL_ZONE]
    assert len(ran_configs) == 1
    assert ran_configs[0].dungeon is SoulDungeon.OROCHI
    assert task.status is TaskStatus.COMPLETED
    assert snap.total_battles == 3
    assert snap.stamina_consumed == 36
    assert snap.current_stamina == 420
    assert snap.last_stop_reason == "达战斗上限"


def test_soul_zone_dsl_execution_validation_and_completion() -> None:
    calls: list[SoulZoneConfig] = []

    def _run_soul(cfg: SoulZoneConfig) -> SoulZoneStats:
        calls.append(cfg)
        return SoulZoneStats(
            dungeon=cfg.dungeon,
            stage=cfg.resolved_stage,
            battles_completed=1,
            stamina_consumed=12,
            last_stamina=100 - len(calls) * 12,
            stopped_scene=Scene.SOUL_ZONE_DETAIL,
            stop_reason=SoulZoneStopReason.MAX_BATTLES_REACHED,
        )

    interp = ScriptInterpreter(
        run_exploration=lambda _c: ExplorationStats(),
        run_realm_raid=lambda _c: RealmRaidStats(),
        run_soul_zone=_run_soul,
    )
    code = """\
hun_tu = soul_zone.preset(dungeon="orochi", stage="魂土")
hun_tu.run_until(stamina_spent >= 36)
"""
    state = interp.execute(code)
    assert len(calls) == 3
    assert calls[0].dungeon is SoulDungeon.OROCHI
    assert calls[0].resolved_stage == "悲鸣"
    assert state.total_battles == 3
    assert state.stamina_consumed == 36

    # 静态参数检查：拦截非法关键字参数
    with pytest.raises(ScriptSyntaxError, match="unexpected keyword"):
        validate_script('soul_zone.run(unknown_arg=1)')

    # 自动补全：soul_zone. 与 dungeon=
    _, member_items = get_completions("soul_zone.", 0, len("soul_zone."), explicit=True)
    member_labels = [it.label for it in member_items]
    assert "run" in member_labels and "preset" in member_labels

    _, val_items = get_completions("soul_zone.run(dungeon=", 0, len("soul_zone.run(dungeon="), explicit=True)
    val_labels = [it.label for it in val_items]
    assert "'orochi'" in val_labels and "'sougenbi'" in val_labels


def test_tui_soul_zone_form_and_80x24_layout(tmp_path: Path) -> None:
    async def _run() -> None:
        app = OnmyojiTUI(
            log_file=None,
            scripts_file=tmp_path / "scripts.json",
            queue_file=tmp_path / "queue.json",
        )
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            task_select = app.query_one("#select-task-type", Select)
            task_select.value = TaskType.SOUL_ZONE.value
            await pilot.pause()

            assert not app.query_one("#form-soul-zone").has_class("hidden")
            assert app.query_one("#form-explore").has_class("hidden")

            stage_select = app.query_one("#soul-stage", Select)
            assert stage_select.value == "悲鸣"
            assert [val for _, val in SoulDungeon.OROCHI.stage_options] == [
                "壹层", "贰层", "叁层", "肆层", "伍层", "陆层",
                "柒层", "捌层", "玖层", "拾层", "悲鸣", "神罚",
            ]
            assert [val for _, val in stage_select._options] == list(SoulDungeon.OROCHI.stages)

            # 切换副本到业原火，下拉框选项与默认层数联动更新
            dungeon_select = app.query_one("#soul-dungeon", Select)
            dungeon_select.value = SoulDungeon.SOUGENBI.value
            await pilot.pause()
            assert [val for _, val in stage_select._options] == ["贪之阵", "嗔之阵", "痴之阵"]
            assert stage_select.value == "痴之阵"

            # 切换副本到日轮之陨与永生之海，验证层数下拉框选项顺序
            dungeon_select.value = SoulDungeon.HIMIKO.value
            await pilot.pause()
            assert [val for _, val in stage_select._options] == ["壹层", "贰层", "叁层", "日蚀"]
            assert stage_select.value == "日蚀"

            dungeon_select.value = SoulDungeon.SEA.value
            await pilot.pause()
            assert [val for _, val in stage_select._options] == ["壹层", "贰层", "叁层", "肆层"]
            assert stage_select.value == "肆层"

            # 切回业原火并选择“贪之阵”添加到执行队列
            dungeon_select.value = SoulDungeon.SOUGENBI.value
            await pilot.pause()
            stage_select.value = "贪之阵"
            await pilot.pause()

            # 添加到执行队列
            app.query_one("#soul-max-battles", Input).value = "12"
            await pilot.click("#btn-add-task")
            await pilot.pause()

            assert len(app._tasks) == 1
            added = app._tasks[0]
            assert added.task_type is TaskType.SOUL_ZONE
            assert isinstance(added.config, SoulZoneConfig)
            assert added.config.dungeon is SoulDungeon.SOUGENBI
            assert added.config.resolved_stage == "贪之阵"
            assert added.config.max_battles == 12

    asyncio.run(_run())


def test_stage_highlight_detection_and_retry_select() -> None:
    # 构造 1600x900 非纯色帧：玖层(y=423)为灰白未选中，悲鸣(y=681)为红笔刷选中
    frame = np.full((900, 1600, 3), (200, 205, 210), dtype=np.uint8)
    frame[0:50, 0:50] = (10, 20, 30)  # 保证画面标准差 > 1.0
    # 悲鸣行绘制选中红底 BGR=(56, 81, 162)
    frame[663:699, 120:260] = (56, 81, 162)

    assert SoulZoneRunner._is_stage_highlighted(frame, Point(175, 681)) is True
    assert SoulZoneRunner._is_stage_highlighted(frame, Point(175, 423)) is False
    # 全零假帧返回 None，不影响无画面单测
    assert SoulZoneRunner._is_stage_highlighted(np.zeros((900, 1600, 3), dtype=np.uint8), Point(175, 681)) is None

    # 模拟第 1 次点击悲鸣后未高亮，第 2 次点击后高亮生效
    unselected = frame.copy()
    unselected[663:699, 120:260] = (200, 205, 210)
    frames = [unselected, frame]
    idx = {"i": 0}

    bot = _FakeSoulBot(initial_scene=Scene.SOUL_ZONE_DETAIL, active_dungeon=SoulDungeon.OROCHI)

    def _detect():
        f = frames[min(idx["i"], len(frames) - 1)]
        idx["i"] += 1
        return Scene.SOUL_ZONE_DETAIL, f

    bot.detect_current_scene = _detect  # type: ignore[method-assign]
    cfg = SoulZoneConfig(
        dungeon=SoulDungeon.OROCHI,
        stage="悲鸣",
        action_delay_range=(0.0, 0.0),
    )
    runner = SoulZoneRunner(
        bot,  # type: ignore[arg-type]
        cfg,
        sleep_fn=lambda _: None,
        stage_scanner=lambda _: [("玖层", Point(175, 423)), ("悲鸣", Point(175, 681))],
    )
    ok, _ = runner._select_stage(unselected)
    assert ok is True
    # 应点击悲鸣 2 次（第 1 次未高亮触发重试，第 2 次确认红底高亮）
    bemin_clicks = [pt for pt in bot.controller.clicks if abs(pt.y - 681) <= 5]
    assert len(bemin_clicks) == 2

