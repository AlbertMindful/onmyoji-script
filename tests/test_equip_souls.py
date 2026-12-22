"""装备御魂任务（EquipSoulsRunner）与 TUI/持久化/实图识别单元测试。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional
from unittest.mock import MagicMock, patch

import cv2
import numpy as np
import pytest

from onmyoji.bot import Bot
from onmyoji.controller import ADBController
from onmyoji.ocr_engine import OcrResult
from onmyoji.tasks.equip_souls import (
    CONFIRM_DIALOG_ROI,
    GROUP_COLUMN_ROI,
    TEAM_LIST_ROI,
    TOAST_ROI,
    EquipSoulsConfig,
    EquipSoulsRunner,
    EquipSoulsStats,
    EquipSoulsStopReason,
    find_equip_button_for_row,
    find_text_in_roi,
    inspect_confirm_dialog,
    inspect_equip_toast,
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
    build_default_equip_souls_config,
)
from onmyoji.types.scene import Scene, SceneElement
from onmyoji.types.types import Point, Size


ROOT = Path(__file__).resolve().parent.parent


def _blank_screen() -> np.ndarray:
    return np.zeros((900, 1600, 3), dtype=np.uint8)


def _ocr_item(text: str, x1: int, y1: int, x2: int, y2: int) -> OcrResult:
    box = ((x1, y1), (x2, y1), (x2, y2), (x1, y2))
    return OcrResult(text=text, box=box, score=0.99)


class FakeEquipBot:
    """模拟多场景进入式神录与预设子窗口的测试 Bot。"""

    def __init__(self, initial_scene: Scene = Scene.COURTYARD) -> None:
        self.scene = initial_scene
        self.origin_scene = initial_scene
        self.clicked_elements: list[SceneElement] = []
        self.clicked_points: list[Point] = []
        self.swipes: list[tuple[Point, Point, float]] = []
        self.navigated_to: list[Scene] = []
        self.capturer = MagicMock()
        self.capturer.capture.side_effect = lambda: _blank_screen()
        self.controller = MagicMock()
        self.controller.click.side_effect = self._record_click
        self.controller.swipe.side_effect = self._record_swipe

    def _record_click(self, pt: Point, area: Size) -> Point:
        self.clicked_points.append(pt)
        return pt

    def _record_swipe(self, start: Point, end: Point, duration: float = 0.5) -> None:
        self.swipes.append((start, end, duration))

    def detect_current_scene(self) -> tuple[Scene, np.ndarray]:
        return self.scene, _blank_screen()

    def navigate_to(self, target: Scene) -> None:
        self.navigated_to.append(target)
        self.scene = target

    def click_scene_element(
        self,
        element: SceneElement,
        text: Optional[str] = None,
        is_precise: bool = True,
        *,
        screen: Optional[np.ndarray] = None,
    ) -> Point:
        self.clicked_elements.append(element)
        if element in (
            SceneElement.BTN_EXPLORE_SHIKIGAMI_MINI,
            SceneElement.BTN_SOUL_SHIKIGAMI_MINI,
            SceneElement.BTN_REALM_SHIKIGAMI_MINI,
        ):
            self.scene = Scene.SHIKIGAMI_RECORDS
        elif element == SceneElement.LABEL_PRESET:
            if self.scene == Scene.SHIKIGAMI_PRESET:
                self.scene = Scene.SHIKIGAMI_RECORDS
            else:
                self.scene = Scene.SHIKIGAMI_PRESET
        elif element == SceneElement.BTN_RETURN:
            if self.scene == Scene.SHIKIGAMI_PRESET:
                self.scene = Scene.SHIKIGAMI_RECORDS
            elif self.scene == Scene.SHIKIGAMI_RECORDS:
                self.scene = self.origin_scene
        return Point(100, 100)


# =============================================================================
# 1. 实图检测测试（真实截图 + 模板匹配 + OCR）
# =============================================================================
def test_real_captures_detect_shikigami_records_and_preset() -> None:
    rec_path = ROOT / "captures" / "snap_20261221_211848_038.png"
    pre_path = ROOT / "captures" / "snap_20261221_211852_544.png"
    if not rec_path.exists() or not pre_path.exists():
        pytest.skip("本地式神录实图截图不存在")

    rec_img = cv2.imread(str(rec_path))
    pre_img = cv2.imread(str(pre_path))

    cap = MagicMock()
    ctrl = MagicMock()
    bot = Bot(cap, ctrl)

    cap.capture.return_value = rec_img
    scene_rec, _ = bot.detect_current_scene()
    assert scene_rec == Scene.SHIKIGAMI_RECORDS

    cap.capture.return_value = pre_img
    scene_pre, _ = bot.detect_current_scene()
    assert scene_pre == Scene.SHIKIGAMI_PRESET

    # OCR 定位分组与阵容 + 一键装备图标定位
    grp = find_text_in_roi(pre_img, GROUP_COLUMN_ROI, "御魂")
    assert grp is not None
    assert grp[1] == "御魂"

    team = find_text_in_roi(pre_img, TEAM_LIST_ROI, "常用辅助1")
    assert team is not None
    equip_pt = find_equip_button_for_row(pre_img, int(team[0].y))
    assert 1220 <= equip_pt.x <= 1256
    assert abs(equip_pt.y - team[0].y) <= 20


def test_real_realm_capture_has_shikigami_entry() -> None:
    realm_path = ROOT / "src" / "onmyoji" / "assets" / "realm.png"
    realm_img = cv2.imread(str(realm_path))
    cap = MagicMock()
    cap.capture.return_value = realm_img
    bot = Bot(cap, MagicMock())
    assert bot.exists_scene_element(
        SceneElement.BTN_REALM_SHIKIGAMI_MINI, screen=realm_img
    )


# =============================================================================
# 2. ADBController.swipe 测试
# =============================================================================
def test_adb_controller_swipe_sends_input_swipe() -> None:
    device = MagicMock()
    ctrl = ADBController(device)
    with patch("onmyoji.controller.time.sleep", return_value=None):
        ctrl.swipe(Point(960, 680), Point(960, 260), duration=0.4)
    device.shell.assert_called_once()
    cmd = device.shell.call_args.args[0]
    assert cmd.startswith("input swipe ")
    parts = cmd.split()
    assert len(parts) == 7
    assert int(parts[6]) >= 80


# =============================================================================
# 3. EquipSoulsRunner 流程测试
# =============================================================================
@pytest.mark.parametrize(
    "start_scene,expected_btn",
    [
        (Scene.REALM_RAID, SceneElement.BTN_REALM_SHIKIGAMI_MINI),
        (Scene.EXPLORATION_STAGE, SceneElement.BTN_EXPLORE_SHIKIGAMI_MINI),
        (Scene.SOUL_ZONE_DETAIL, SceneElement.BTN_SOUL_SHIKIGAMI_MINI),
    ],
)
def test_equip_souls_enters_directly_from_scene_and_returns(
    start_scene: Scene, expected_btn: SceneElement
) -> None:
    bot = FakeEquipBot(initial_scene=start_scene)
    cfg = EquipSoulsConfig(group_name="御魂", team_name="魂土", return_after_equip=True)

    def fake_ocr_roi(screen, roi):
        if roi == GROUP_COLUMN_ROI:
            return [_ocr_item("main", 60, 40, 120, 65), _ocr_item("御魂", 60, 200, 120, 235)]
        if roi == TEAM_LIST_ROI:
            return [_ocr_item("魂土", 80, 30, 160, 60)]
        if roi == CONFIRM_DIALOG_ROI:
            return [
                _ocr_item("即将为全队式神更换预设御魂", 60, 80, 420, 120),
                _ocr_item("取消", 80, 200, 180, 240),
                _ocr_item("确定", 340, 200, 440, 240),
            ]
        return []

    with patch("onmyoji.tasks.equip_souls._ocr_roi", side_effect=fake_ocr_roi):
        runner = EquipSoulsRunner(bot, cfg, sleep_fn=lambda _: None)
        stats = runner.run()

    assert stats.equipped is True
    assert stats.stop_reason is EquipSoulsStopReason.EQUIPPED
    assert stats.entry_scene == start_scene
    assert stats.stopped_scene == start_scene
    assert expected_btn in bot.clicked_elements
    assert SceneElement.LABEL_PRESET in bot.clicked_elements
    assert bot.clicked_elements.count(SceneElement.BTN_RETURN) == 2


def test_equip_souls_handles_already_equipped_toast() -> None:
    bot = FakeEquipBot(initial_scene=Scene.COURTYARD)
    cfg = EquipSoulsConfig(team_name="常用输出", return_after_equip=True)

    def fake_ocr_roi(screen, roi):
        if roi == TEAM_LIST_ROI:
            return [_ocr_item("常用输出", 80, 30, 190, 60)]
        if roi == TOAST_ROI:
            return [_ocr_item("全队正在使用预设御魂和阴阳术", 200, 50, 700, 90)]
        return []

    with patch("onmyoji.tasks.equip_souls._ocr_roi", side_effect=fake_ocr_roi):
        runner = EquipSoulsRunner(bot, cfg, sleep_fn=lambda _: None)
        stats = runner.run()

    assert stats.equipped is True
    assert stats.already_equipped is True
    assert stats.stop_reason is EquipSoulsStopReason.ALREADY_EQUIPPED
    assert Scene.SHIKIGAMI_RECORDS in bot.navigated_to
    assert stats.stopped_scene == Scene.COURTYARD


def test_equip_souls_handles_incomplete_preset_toast() -> None:
    bot = FakeEquipBot(initial_scene=Scene.SHIKIGAMI_RECORDS)
    cfg = EquipSoulsConfig(team_name="预备式神1", return_after_equip=True)

    def fake_ocr_roi(screen, roi):
        if roi == TEAM_LIST_ROI:
            return [_ocr_item("预备式神1", 80, 200, 190, 230)]
        if roi == TOAST_ROI:
            return [
                _ocr_item(
                    "在队伍详情界面完成全队式神的御魂预设后，才可以一键装备全队预设御魂",
                    100,
                    50,
                    900,
                    90,
                )
            ]
        return []

    with patch("onmyoji.tasks.equip_souls._ocr_roi", side_effect=fake_ocr_roi):
        runner = EquipSoulsRunner(bot, cfg, sleep_fn=lambda _: None)
        stats = runner.run()

    assert stats.equipped is False
    assert stats.stop_reason is EquipSoulsStopReason.PRESET_INCOMPLETE
    # 从式神录启动时只关闭预设弹窗，不退出式神录
    assert stats.stopped_scene == Scene.SHIKIGAMI_RECORDS


def test_equip_souls_scrolls_to_find_group_and_team() -> None:
    bot = FakeEquipBot(initial_scene=Scene.SHIKIGAMI_PRESET)
    cfg = EquipSoulsConfig(
        group_name="秘闻",
        team_name="十层速刷",
        max_group_scrolls=2,
        max_team_scrolls=2,
        return_after_equip=False,
    )
    calls = {"group": 0, "team": 0}

    def fake_ocr_roi(screen, roi):
        if roi == GROUP_COLUMN_ROI:
            calls["group"] += 1
            if calls["group"] == 1:
                return [_ocr_item("main", 60, 40, 120, 65)]
            return [_ocr_item("秘闻", 60, 40, 120, 65)]
        if roi == TEAM_LIST_ROI:
            calls["team"] += 1
            if calls["team"] == 1:
                return [_ocr_item("其他队伍", 80, 30, 180, 60)]
            return [_ocr_item("十层速刷", 80, 200, 190, 230)]
        if roi == CONFIRM_DIALOG_ROI:
            return [
                _ocr_item("即将为全队式神更换预设御魂", 60, 80, 420, 120),
                _ocr_item("确定", 340, 200, 440, 240),
            ]
        return []

    with patch("onmyoji.tasks.equip_souls._ocr_roi", side_effect=fake_ocr_roi):
        runner = EquipSoulsRunner(bot, cfg, sleep_fn=lambda _: None)
        stats = runner.run()

    assert stats.equipped is True
    assert stats.matched_group == "秘闻"
    assert stats.matched_team == "十层速刷"
    assert len(bot.swipes) == 2


# =============================================================================
# 4. QueueStore / QueueExecutor / TUI 集成测试
# =============================================================================
def test_queue_store_roundtrip_equip_souls(tmp_path: Path) -> None:
    store = QueueStore(tmp_path / "queue.json")
    task = QueuedTask(
        task_type=TaskType.EQUIP_SOULS,
        config=build_default_equip_souls_config(
            group_name="御魂",
            team_name="魂土",
            return_after_equip=False,
            max_team_scrolls=8,
        ),
        config_mode=ConfigMode.ADVANCED,
    )
    store.save([task], return_to_courtyard=False)
    loaded, ret = store.load()
    assert ret is False
    assert len(loaded) == 1
    assert loaded[0].task_type is TaskType.EQUIP_SOULS
    assert loaded[0].config_mode is ConfigMode.ADVANCED
    assert isinstance(loaded[0].config, EquipSoulsConfig)
    assert loaded[0].config.group_name == "御魂"
    assert loaded[0].config.team_name == "魂土"
    assert loaded[0].config.return_after_equip is False
    assert loaded[0].config.max_team_scrolls == 8
    assert loaded[0].config_summary() == "御魂/魂土 · 留式神录"


def test_queue_executor_runs_equip_souls_without_forcing_courtyard() -> None:
    bot = FakeEquipBot(initial_scene=Scene.REALM_RAID)
    ran_configs: list[EquipSoulsConfig] = []

    class StubEquipRunner:
        def __init__(self, b, cfg, sleep_fn=None):
            ran_configs.append(cfg)
            self.stats = EquipSoulsStats(
                equipped=True,
                entry_scene=Scene.REALM_RAID,
                stopped_scene=Scene.REALM_RAID,
                stop_reason=EquipSoulsStopReason.EQUIPPED,
            )

        def run(self):
            return self.stats

    controller = ExecutionController()
    executor = QueueExecutor(
        lambda: bot,
        controller,
        equip_souls_runner_factory=StubEquipRunner,
        return_to_courtyard_on_finish=False,
    )
    task = QueuedTask(
        task_type=TaskType.EQUIP_SOULS,
        config=build_default_equip_souls_config(group_name="斗技", team_name="队伍1"),
    )
    snap = executor.run_queue([task])

    assert len(ran_configs) == 1
    assert ran_configs[0].group_name == "斗技"
    assert ran_configs[0].team_name == "队伍1"
    assert task.status is TaskStatus.COMPLETED
    assert task.result_summary == "已装备预设"
    assert snap.last_stop_reason == "已装备预设"
    assert snap.current_scene == "结界突破"
    assert bot.navigated_to == []


def test_tui_equip_souls_form_and_queue_persistence(tmp_path: Path) -> None:
    async def _run() -> None:
        queue_file = tmp_path / "tui_queue.json"
        app = OnmyojiTUI(
            log_file=None,
            scripts_file=tmp_path / "scripts.json",
            queue_file=queue_file,
        )
        async with app.run_test(size=(80, 24)) as pilot:
            select = app.query_one("#select-task-type")
            select.value = TaskType.EQUIP_SOULS.value
            await pilot.pause()

            assert not app.query_one("#form-equip-souls").has_class("hidden")
            assert app.query_one("#form-explore").has_class("hidden")

            # 未填阵容名时不允许添加
            await pilot.click("#btn-add-task")
            await pilot.pause()
            assert len(app._tasks) == 0
            app.clear_notifications()
            await pilot.pause()

            # 填写分组和阵容名后添加到队列并持久化
            app.query_one("#equip-group-name").value = "常用"
            app.query_one("#equip-team-name").value = "常用输出"
            await pilot.pause()
            app.query_one("#btn-add-task").press()
            await pilot.pause()

            assert len(app._tasks) == 1
            assert app._tasks[0].task_type is TaskType.EQUIP_SOULS
            assert app._tasks[0].config_summary() == "常用/常用输出"
            assert queue_file.exists()

    asyncio.run(_run())


def test_find_text_in_roi_avoids_prefix_false_positive() -> None:
    screen = _blank_screen()
    with patch(
        "onmyoji.tasks.equip_souls._ocr_roi",
        return_value=[
            _ocr_item("魂土白蛋队", 40, 20, 180, 50),
            _ocr_item("常用输出队", 40, 90, 180, 120),
        ],
    ):
        assert find_text_in_roi(screen, TEAM_LIST_ROI, "魂土") is None
        assert find_text_in_roi(screen, TEAM_LIST_ROI, "常用") is None
        matched = find_text_in_roi(screen, TEAM_LIST_ROI, "常用输出")
        assert matched is not None
        assert matched[1] == "常用输出队"


def test_equip_souls_reverse_scrolls_to_find_top_item() -> None:
    """验证列表初始停在底部时，向下翻页未果后会自动向上回滚找到顶部目标。"""
    bot = FakeEquipBot(initial_scene=Scene.SHIKIGAMI_PRESET)
    cfg = EquipSoulsConfig(
        team_name="顶部魂土",
        max_team_scrolls=1,
        return_after_equip=False,
    )
    seen_team_scans = {"n": 0}

    def fake_ocr_roi(screen, roi):
        if roi == TEAM_LIST_ROI:
            seen_team_scans["n"] += 1
            if seen_team_scans["n"] <= 2:
                return [_ocr_item("底部队伍", 80, 30, 180, 60)]
            return [_ocr_item("顶部魂土", 80, 30, 180, 60)]
        if roi == CONFIRM_DIALOG_ROI:
            return [
                _ocr_item("即将为全队式神更换预设御魂", 60, 80, 420, 120),
                _ocr_item("确定", 340, 200, 440, 240),
            ]
        return []

    with patch("onmyoji.tasks.equip_souls._ocr_roi", side_effect=fake_ocr_roi):
        runner = EquipSoulsRunner(bot, cfg, sleep_fn=lambda _: None)
        stats = runner.run()

    assert stats.equipped is True
    assert stats.matched_team == "顶部魂土"
    assert any(s.y > e.y for s, e, _ in bot.swipes)
    assert any(s.y < e.y for s, e, _ in bot.swipes)


def test_real_confirm_dialog_captures_locate_confirm_button() -> None:
    paths = [
        ROOT / "captures" / "snap_20261222_122840_096.png",
        ROOT / "captures" / "snap_20261222_122845_762.png",
    ]
    if not all(p.exists() for p in paths):
        pytest.skip("本地装备御魂确认弹窗实图截图不存在")

    for path in paths:
        img = cv2.imread(str(path))
        pt = inspect_confirm_dialog(img)
        assert pt is not None
        assert 900 <= pt.x <= 990
        assert 520 <= pt.y <= 575


def test_equip_souls_retries_confirm_click_with_proper_size_until_dismissed() -> None:
    bot = FakeEquipBot(initial_scene=Scene.SHIKIGAMI_PRESET)
    recorded_areas: list[Size] = []

    def _record_click_with_area(pt: Point, area: Size) -> Point:
        bot.clicked_points.append(pt)
        recorded_areas.append(area)
        return pt

    bot.controller.click.side_effect = _record_click_with_area
    cfg = EquipSoulsConfig(
        group_name="御魂",
        team_name="魂土20s",
        return_after_equip=False,
        action_retries=3,
    )
    confirm_checks = {"n": 0}

    def fake_ocr_roi(screen, roi):
        if roi == GROUP_COLUMN_ROI:
            return [_ocr_item("御魂", 60, 200, 120, 235)]
        if roi == TEAM_LIST_ROI:
            return [_ocr_item("魂土20s", 80, 30, 180, 60)]
        if roi == CONFIRM_DIALOG_ROI:
            confirm_checks["n"] += 1
            # 第 1 次检测到弹窗，第 2 次（首次点确定后）仍在弹窗中，第 3 次（重试后）已关闭
            if confirm_checks["n"] <= 2:
                return [
                    _ocr_item("即将更换式神食灵的预设御魂", 120, 120, 560, 150),
                    _ocr_item("取消", 158, 268, 236, 308),
                    _ocr_item("确定", 441, 267, 523, 309),
                ]
            return []
        return []

    with patch("onmyoji.tasks.equip_souls._ocr_roi", side_effect=fake_ocr_roi):
        runner = EquipSoulsRunner(bot, cfg, sleep_fn=lambda _: None)
        stats = runner.run()

    assert stats.equipped is True
    assert stats.stop_reason is EquipSoulsStopReason.EQUIPPED
    # 验证分组点击与确定按钮点击均符合 Size(height, width) 且高 < 宽
    assert recorded_areas[0] == Size(48, 140)
    confirm_areas = [a for a in recorded_areas if a == Size(40, 130)]
    assert len(confirm_areas) == 2


def test_equip_souls_early_stops_when_team_missing_in_short_or_empty_group() -> None:
    # 1) 分组仅有 1 个阵容，目标不存在时触底/触顶立即结束（最多各滑 1 次，不再盲滑 14 次）
    bot = FakeEquipBot(initial_scene=Scene.SHIKIGAMI_RECORDS)
    cfg = EquipSoulsConfig(
        group_name="御魂",
        team_name="魂土",
        max_team_scrolls=6,
        return_after_equip=True,
    )

    def fake_ocr_short(screen, roi):
        if roi == GROUP_COLUMN_ROI:
            return [_ocr_item("御魂", 60, 200, 120, 235)]
        if roi == TEAM_LIST_ROI:
            return [_ocr_item("魂土20s", 80, 30, 180, 60)]
        return []

    with patch("onmyoji.tasks.equip_souls._ocr_roi", side_effect=fake_ocr_short):
        runner = EquipSoulsRunner(bot, cfg, sleep_fn=lambda _: None)
        stats = runner.run()

    assert stats.equipped is False
    assert stats.stop_reason is EquipSoulsStopReason.TEAM_NOT_FOUND
    assert stats.seen_labels == ("魂土20s",)
    assert len(bot.swipes) == 2
    assert stats.stopped_scene == Scene.SHIKIGAMI_RECORDS

    # 2) 分组为空（无任何预设阵容）时 0 次滑动直接智能结束
    bot_empty = FakeEquipBot(initial_scene=Scene.SHIKIGAMI_PRESET)

    def fake_ocr_empty(screen, roi):
        if roi == GROUP_COLUMN_ROI:
            return [_ocr_item("御魂", 60, 200, 120, 235)]
        if roi == TEAM_LIST_ROI:
            return []
        return []

    with patch("onmyoji.tasks.equip_souls._ocr_roi", side_effect=fake_ocr_empty):
        runner_empty = EquipSoulsRunner(
            bot_empty,
            EquipSoulsConfig(group_name="御魂", team_name="魂土", return_after_equip=False),
            sleep_fn=lambda _: None,
        )
        stats_empty = runner_empty.run()

    assert stats_empty.stop_reason is EquipSoulsStopReason.TEAM_NOT_FOUND
    assert stats_empty.seen_labels == ()
    assert len(bot_empty.swipes) == 0

