"""战斗场景内队伍预设切换（battle_preset）、三战斗配置、队列持久化与 DSL 单元测试。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from onmyoji.dsl import (
    ScriptInterpreter,
    get_completions,
    validate_script,
)
from onmyoji.tasks import (
    BattlePresetResult,
    BattlePresetStatus,
    ExplorationConfig,
    ExplorationRunner,
    ExplorationStats,
    RealmRaidConfig,
    RealmRaidRunner,
    RealmRaidStats,
    SoulDungeon,
    SoulZoneConfig,
    SoulZoneRunner,
    SoulZoneStats,
    apply_battle_preset,
    parse_preset_team_spec,
)
from onmyoji.tasks.battle_preset import (
    BATTLE_PRESET_CONFIRM_ROI,
    BATTLE_PRESET_DEPLOY_ROI,
    BATTLE_PRESET_DISMISS_POINT,
    BATTLE_PRESET_ENTRY_BUTTONS,
    BATTLE_PRESET_GROUP_ROI,
    BATTLE_PRESET_LAYOUTS,
    BATTLE_PRESET_TEAM_ROI,
    is_battle_preset_popup_open,
)
from onmyoji.tui.queue_store import QueueStore
from onmyoji.tui.runner import (
    ConfigMode,
    QueuedTask,
    TaskType,
    build_default_exploration_config,
    build_default_realm_config,
    build_default_soul_zone_config,
)
from onmyoji.types.scene import Scene
from onmyoji.types.types import Point


@dataclass
class _FakeOCRItem:
    text: str
    box: list[list[float]]
    score: float = 0.99


def _box(x: int, y: int, w: int = 80, h: int = 24) -> list[list[float]]:
    return [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]


def _dummy_screen(tag: int = 0) -> np.ndarray:
    img = np.zeros((900, 1600, 3), dtype=np.uint8)
    img[0, 0, 0] = tag % 256
    return img


class _FakeBot:
    def __init__(self, screens: list[np.ndarray]) -> None:
        self._screens = list(screens)
        self._idx = 0
        self.clicks: list[Point] = []
        self.swipes: list[tuple[Point, Point]] = []
        self.capturer = MagicMock()
        self.capturer.capture.side_effect = self._capture
        self.controller = MagicMock()
        self.controller.click.side_effect = self._click
        self.controller.swipe.side_effect = self._swipe

    def _capture(self) -> np.ndarray:
        frame = self._screens[min(self._idx, len(self._screens) - 1)]
        if self._idx < len(self._screens) - 1:
            self._idx += 1
        return frame

    def _click(self, pt: Point, *args, **kwargs) -> None:
        self.clicks.append(pt)

    def _swipe(self, start: Point, end: Point, *args, **kwargs) -> None:
        self.swipes.append((start, end))


# ---------------------------------------------------------------------------
# 1. parse_preset_team_spec
# ---------------------------------------------------------------------------
def test_parse_preset_team_spec() -> None:
    assert parse_preset_team_spec("") == ("", "")
    assert parse_preset_team_spec("   ") == ("", "")
    assert parse_preset_team_spec("魂土20s") == ("", "魂土20s")
    assert parse_preset_team_spec("御魂/魂土20s") == ("御魂", "魂土20s")
    assert parse_preset_team_spec(" 御魂 ／ 魂土20s ") == ("御魂", "魂土20s")


# ---------------------------------------------------------------------------
# 2. apply_battle_preset 行为测试
# ---------------------------------------------------------------------------
def test_apply_battle_preset_skips_when_empty() -> None:
    bot = _FakeBot([_dummy_screen(0)])
    res = apply_battle_preset(bot, Scene.SOUL_ZONE_DETAIL, "", sleep_fn=lambda _: None)
    assert res.status is BattlePresetStatus.SKIPPED
    assert not res.applied
    assert bot.clicks == []


def test_apply_battle_preset_unsupported_scene() -> None:
    bot = _FakeBot([_dummy_screen(0)])
    res = apply_battle_preset(bot, Scene.COURTYARD, "魂土", sleep_fn=lambda _: None)
    assert res.status is BattlePresetStatus.UNSUPPORTED_SCENE
    assert not res.applied
    assert bot.clicks == []


def test_apply_battle_preset_with_confirm_dialog_and_retry() -> None:
    # Frame 0: initial screen (popup closed)
    # Frame 1: popup opened (出战 visible)
    # Frame 2: group ROI scan -> matches 御魂
    # Frame 3: team ROI scan -> matches 魂土20s
    # Frame 4: deploy button scan
    # Frame 5: confirm dialog visible (御魂不一致)
    # Frame 6: after 1st confirm click, confirm dialog still visible -> retry!
    # Frame 7: after 2nd confirm click, confirm dialog gone -> success!
    bot = _FakeBot([_dummy_screen(i) for i in range(8)])

    def fake_ocr(screen: np.ndarray, roi: tuple[Point, Point]):
        tag = int(screen[0, 0, 0])
        if roi == BATTLE_PRESET_DEPLOY_ROI:
            if tag in (1, 2, 3, 4):
                return [_FakeOCRItem("出战", _box(60, 20))]
            return []
        if roi == BATTLE_PRESET_GROUP_ROI:
            if tag == 2:
                return [_FakeOCRItem("日常", _box(20, 40)), _FakeOCRItem("御魂", _box(20, 120))]
            return []
        if roi == BATTLE_PRESET_TEAM_ROI:
            if tag == 3:
                return [_FakeOCRItem("魂土20s", _box(40, 80))]
            return []
        if roi == BATTLE_PRESET_CONFIRM_ROI:
            if tag in (5, 6):
                return [
                    _FakeOCRItem("御魂不一致，是否自动装配御魂并出战？", _box(60, 60)),
                    _FakeOCRItem("取消", _box(120, 220)),
                    _FakeOCRItem("确定", _box(400, 220)),
                ]
            return []
        return []

    with patch("onmyoji.tasks.battle_preset._ocr_roi", side_effect=fake_ocr):
        res = apply_battle_preset(
            bot,
            Scene.SOUL_ZONE_DETAIL,
            "御魂/魂土20s",
            sleep_fn=lambda _: None,
        )

    assert res.applied is True
    assert res.souls_equipped is True
    assert res.status is BattlePresetStatus.APPLIED_WITH_SOULS
    assert res.matched_group == "御魂"
    assert res.matched_team == "魂土20s"
    # Click sequence: entry button, group, team, deploy, confirm(1st), confirm(2nd)
    assert len(bot.clicks) == 6
    assert bot.clicks[0] == BATTLE_PRESET_ENTRY_BUTTONS[Scene.SOUL_ZONE_DETAIL][0]


def test_apply_battle_preset_without_confirm_dialog() -> None:
    # REALM_RAID uses its own right-shifted popup layout (x≈792..1450)
    layout = BATTLE_PRESET_LAYOUTS[Scene.REALM_RAID]
    # Frame 0: closed; Frame 1: opened; Frame 2: team scan (no group specified);
    # Frame 3: after-select check (no confirm, deploy visible);
    # Frame 4: popup closed, no confirm dialog; Frame 5: recheck still no dialog
    bot = _FakeBot([_dummy_screen(i) for i in range(6)])

    def fake_ocr(screen: np.ndarray, roi: tuple[Point, Point]):
        tag = int(screen[0, 0, 0])
        if roi == layout.deploy_roi:
            return [_FakeOCRItem("出战", _box(60, 20))] if tag in (1, 2, 3) else []
        if roi == layout.team_roi:
            return [_FakeOCRItem("突破速刷", _box(40, 80))] if tag == 2 else []
        if roi == BATTLE_PRESET_CONFIRM_ROI:
            return []
        return []

    with patch("onmyoji.tasks.battle_preset._ocr_roi", side_effect=fake_ocr):
        res = apply_battle_preset(
            bot,
            Scene.REALM_RAID,
            "突破速刷",
            sleep_fn=lambda _: None,
        )

    assert res.applied is True
    assert res.souls_equipped is False
    assert res.status is BattlePresetStatus.APPLIED
    assert res.matched_team == "突破速刷"
    # Click sequence: entry button, team, deploy
    assert len(bot.clicks) == 3
    assert bot.clicks[0] == layout.entry_center
    assert bot.clicks[2].x >= layout.deploy_roi[0].x


def test_apply_battle_preset_missing_group_early_stops_and_dismisses() -> None:
    # EXPLORATION_STAGE opens without a bottom 「出战」 button; detected via group column
    layout = BATTLE_PRESET_LAYOUTS[Scene.EXPLORATION_STAGE]
    bot = _FakeBot([_dummy_screen(0)] + [_dummy_screen(1)] * 10)

    def fake_ocr(screen: np.ndarray, roi: tuple[Point, Point]):
        tag = int(screen[0, 0, 0])
        if roi == layout.group_roi and tag == 1:
            return [_FakeOCRItem("默认", _box(20, 40)), _FakeOCRItem("斗技", _box(20, 120))]
        return []

    with patch("onmyoji.tasks.battle_preset._ocr_roi", side_effect=fake_ocr):
        res = apply_battle_preset(
            bot,
            Scene.EXPLORATION_STAGE,
            "不存在分组/狗粮",
            max_group_scrolls=4,
            sleep_fn=lambda _: None,
        )

    assert res.applied is False
    assert res.status is BattlePresetStatus.GROUP_NOT_FOUND
    assert res.seen_labels == ("默认", "斗技")
    # 1 swipe down (no change -> break) + 1 swipe up (no change -> break) = 2 swipes, not 10
    assert len(bot.swipes) == 2
    # Final click dismisses the popup using EXPLORATION_STAGE's dismiss point
    assert bot.clicks[-1] == layout.dismiss_point


def test_apply_battle_preset_no_group_scans_visible_groups() -> None:
    # EXPLORATION_STAGE: scans visible groups, clicks equip-souls icon on target row, handles ALREADY_EQUIPPED toast, dismisses popup
    from onmyoji.tasks.equip_souls import EquipSoulsStopReason

    layout = BATTLE_PRESET_LAYOUTS[Scene.EXPLORATION_STAGE]
    state = {"group": "默认", "equipped_clicked": False, "closed": False}

    class _DynamicBot(_FakeBot):
        def _click(self, pt: Point, *args, **kwargs) -> None:
            super()._click(pt, *args, **kwargs)
            if (
                layout.group_roi[0].x <= pt.x <= layout.group_roi[1].x
                and pt.y > layout.group_roi[0].y + 100
            ):
                state["group"] = "御魂"
            elif pt.x == layout.equip_icon_x:
                state["equipped_clicked"] = True
            elif pt == layout.dismiss_point:
                state["closed"] = True

    bot = _DynamicBot([_dummy_screen(0)] + [_dummy_screen(1)] * 20)

    def fake_ocr(screen: np.ndarray, roi: tuple[Point, Point]):
        tag = int(screen[0, 0, 0])
        if tag != 1 or state["closed"]:
            return []
        if roi == layout.group_roi:
            return [
                _FakeOCRItem("默认", _box(20, 40)),
                _FakeOCRItem("御魂", _box(20, 150)),
            ]
        if roi == layout.team_roi:
            if state["group"] == "御魂":
                return [_FakeOCRItem("困28狗粮", _box(40, 80))]
            return [_FakeOCRItem("其他队伍", _box(40, 80))]
        return []

    with (
        patch("onmyoji.tasks.battle_preset._ocr_roi", side_effect=fake_ocr),
        patch(
            "onmyoji.tasks.battle_preset.inspect_equip_toast",
            side_effect=lambda _: (
                EquipSoulsStopReason.ALREADY_EQUIPPED
                if state["equipped_clicked"]
                else None
            ),
        ),
    ):
        res = apply_battle_preset(
            bot,
            Scene.EXPLORATION_STAGE,
            "困28狗粮",
            max_team_scrolls=0,
            sleep_fn=lambda _: None,
        )

    assert res.applied is True
    assert res.souls_equipped is False
    assert res.status is BattlePresetStatus.APPLIED
    assert res.matched_group == "御魂"
    assert res.matched_team == "困28狗粮"
    assert state["equipped_clicked"] is True
    assert bot.clicks[-1] == layout.dismiss_point


def test_apply_battle_preset_exploration_equip_confirm_dialog() -> None:
    # EXPLORATION_STAGE: clicks equip-souls icon at x=1051, confirms soul-equip dialog, and dismisses popup
    layout = BATTLE_PRESET_LAYOUTS[Scene.EXPLORATION_STAGE]
    state = {"phase": "closed"}

    class _ExpConfirmBot(_FakeBot):
        def _click(self, pt: Point, *args, **kwargs) -> None:
            super()._click(pt, *args, **kwargs)
            if pt == layout.entry_center:
                state["phase"] = "open"
            elif pt.x == layout.equip_icon_x and state["phase"] == "open":
                state["phase"] = "confirm"
            elif state["phase"] == "confirm":
                state["phase"] = "confirmed"
            elif pt == layout.dismiss_point and state["phase"] == "confirmed":
                state["phase"] = "done"

    bot = _ExpConfirmBot([_dummy_screen(1)] * 16)

    def fake_ocr(screen: np.ndarray, roi: tuple[Point, Point]):
        if state["phase"] in ("open", "confirmed"):
            if roi == layout.group_roi:
                return [_FakeOCRItem("默认", _box(20, 40)), _FakeOCRItem("御魂", _box(20, 100))]
            if roi == layout.team_roi:
                return [_FakeOCRItem("探索", _box(40, 355))]
        elif state["phase"] == "confirm":
            if roi == BATTLE_PRESET_CONFIRM_ROI:
                return [
                    _FakeOCRItem("即将为全队式神更换预设御魂", _box(60, 60)),
                    _FakeOCRItem("取消", _box(120, 220)),
                    _FakeOCRItem("确定", _box(400, 220)),
                ]
        return []

    with patch("onmyoji.tasks.battle_preset._ocr_roi", side_effect=fake_ocr):
        res = apply_battle_preset(
            bot,
            Scene.EXPLORATION_STAGE,
            "探索",
            sleep_fn=lambda _: None,
        )

    assert res.applied is True
    assert res.souls_equipped is True
    assert res.status is BattlePresetStatus.APPLIED_WITH_SOULS
    assert res.matched_team == "探索"
    assert any(pt.x == layout.equip_icon_x for pt in bot.clicks)
    assert bot.clicks[-1] == layout.dismiss_point


# ---------------------------------------------------------------------------
# 3. 三个战斗 Runner 的集成（默认留空不切，填写时切换一次）
# ---------------------------------------------------------------------------
def test_exploration_runner_preset_team_hook() -> None:
    screen = _dummy_screen(0)
    bot = MagicMock()
    bot.detect_current_scene.return_value = (Scene.EXPLORATION_STAGE, screen)

    # Empty preset_team -> does not call apply_battle_preset
    runner_empty = ExplorationRunner(bot, ExplorationConfig(preset_team=""), sleep_fn=lambda _: None)
    with patch("onmyoji.tasks.exploration.apply_battle_preset") as mock_apply:
        runner_empty._apply_preset_team_if_configured(screen)
        mock_apply.assert_not_called()

    # Non-empty preset_team -> calls apply_battle_preset with Scene.EXPLORATION_STAGE
    runner_set = ExplorationRunner(
        bot, ExplorationConfig(preset_team="探索/狗粮"), sleep_fn=lambda _: None
    )
    with patch(
        "onmyoji.tasks.exploration.apply_battle_preset",
        return_value=BattlePresetResult(applied=True, status=BattlePresetStatus.APPLIED),
    ) as mock_apply:
        runner_set._apply_preset_team_if_configured(screen)
        mock_apply.assert_called_once()
        assert mock_apply.call_args.args[1] is Scene.EXPLORATION_STAGE
        assert mock_apply.call_args.args[2] == "探索/狗粮"


def test_realm_raid_runner_preset_team_hook() -> None:
    screen = _dummy_screen(0)
    bot = MagicMock()
    bot.detect_current_scene.return_value = (Scene.REALM_RAID, screen)

    # Empty preset_team -> skipped even when entering run()
    runner_empty = RealmRaidRunner(
        bot,
        RealmRaidConfig(preset_team="", ensure_team_locked=False, max_rounds=1),
        sleep_fn=lambda _: None,
    )
    with (
        patch("onmyoji.tasks.realm_raid.apply_battle_preset") as mock_apply,
        patch.object(runner_empty, "_read_tickets", return_value=(10, 30)),
        patch.object(runner_empty, "_scan_targets", return_value=[]),
    ):
        runner_empty.run()
        mock_apply.assert_not_called()

    # ensure_team_locked=True -> outer Scene.REALM_RAID preset switch
    runner_locked = RealmRaidRunner(
        bot,
        RealmRaidConfig(preset_team="突破/速刷", ensure_team_locked=True, max_rounds=1),
        sleep_fn=lambda _: None,
    )
    with (
        patch(
            "onmyoji.tasks.realm_raid.apply_battle_preset",
            return_value=BattlePresetResult(applied=True, status=BattlePresetStatus.APPLIED),
        ) as mock_apply,
        patch.object(runner_locked, "_ensure_team_locked", return_value=None),
        patch.object(runner_locked, "_read_tickets", return_value=(10, 30)),
        patch.object(runner_locked, "_scan_targets", return_value=[]),
    ):
        runner_locked.run()
        mock_apply.assert_called_once()
        assert mock_apply.call_args.args[1] is Scene.REALM_RAID
        assert mock_apply.call_args.args[2] == "突破/速刷"

    # ensure_team_locked=False -> deferred to Scene.BATTLE_PREPARE
    runner_unlocked = RealmRaidRunner(
        bot,
        RealmRaidConfig(preset_team="突破/速刷", ensure_team_locked=False, max_rounds=1),
        sleep_fn=lambda _: None,
    )
    with (
        patch(
            "onmyoji.tasks.realm_raid.apply_battle_preset",
            return_value=BattlePresetResult(applied=True, status=BattlePresetStatus.APPLIED),
        ) as mock_apply,
        patch.object(runner_unlocked, "_read_tickets", return_value=(10, 30)),
        patch.object(runner_unlocked, "_scan_targets", return_value=[]),
    ):
        runner_unlocked.run()
        mock_apply.assert_not_called()
        runner_unlocked._prepare_before_ready()
        mock_apply.assert_called_once()
        assert mock_apply.call_args.args[1] is Scene.BATTLE_PREPARE
        assert mock_apply.call_args.args[2] == "突破/速刷"


def test_soul_zone_runner_preset_team_hook() -> None:
    from onmyoji.tasks.soul_zone import SoulZoneStopReason

    screen = _dummy_screen(0)
    bot = MagicMock()
    bot.detect_current_scene.return_value = (Scene.SOUL_ZONE_DETAIL, screen)

    runner_empty = SoulZoneRunner(
        bot,
        SoulZoneConfig(preset_team="", ensure_team_locked=False, max_battles=1),
        sleep_fn=lambda _: None,
    )
    with (
        patch("onmyoji.tasks.soul_zone.apply_battle_preset") as mock_apply,
        patch.object(runner_empty, "_ensure_dungeon_tab", return_value=screen),
        patch.object(runner_empty, "_select_stage", return_value=(True, screen)),
        patch.object(
            runner_empty,
            "_check_stop_conditions",
            return_value=SoulZoneStopReason.INSUFFICIENT_STAMINA,
        ),
    ):
        runner_empty.run()
        mock_apply.assert_not_called()

    # ensure_team_locked=True -> outer Scene.SOUL_ZONE_DETAIL preset switch
    runner_locked = SoulZoneRunner(
        bot,
        SoulZoneConfig(preset_team="御魂/魂土", ensure_team_locked=True, max_battles=1),
        sleep_fn=lambda _: None,
    )
    with (
        patch(
            "onmyoji.tasks.soul_zone.apply_battle_preset",
            return_value=BattlePresetResult(applied=True, status=BattlePresetStatus.APPLIED),
        ) as mock_apply,
        patch.object(runner_locked, "_ensure_dungeon_tab", return_value=screen),
        patch.object(runner_locked, "_select_stage", return_value=(True, screen)),
        patch.object(runner_locked, "_ensure_team_locked", return_value=None),
        patch.object(
            runner_locked,
            "_check_stop_conditions",
            return_value=SoulZoneStopReason.INSUFFICIENT_STAMINA,
        ),
    ):
        runner_locked.run()
        mock_apply.assert_called_once()
        assert mock_apply.call_args.args[1] is Scene.SOUL_ZONE_DETAIL
        assert mock_apply.call_args.args[2] == "御魂/魂土"

    # ensure_team_locked=False -> deferred to Scene.BATTLE_PREPARE
    runner_unlocked = SoulZoneRunner(
        bot,
        SoulZoneConfig(preset_team="御魂/魂土", ensure_team_locked=False, max_battles=1),
        sleep_fn=lambda _: None,
    )
    with (
        patch(
            "onmyoji.tasks.soul_zone.apply_battle_preset",
            return_value=BattlePresetResult(applied=True, status=BattlePresetStatus.APPLIED),
        ) as mock_apply,
        patch.object(runner_unlocked, "_ensure_dungeon_tab", return_value=screen),
        patch.object(runner_unlocked, "_select_stage", return_value=(True, screen)),
        patch.object(
            runner_unlocked,
            "_check_stop_conditions",
            return_value=SoulZoneStopReason.INSUFFICIENT_STAMINA,
        ),
    ):
        runner_unlocked.run()
        mock_apply.assert_not_called()
        runner_unlocked._prepare_before_ready()
        mock_apply.assert_called_once()
        assert mock_apply.call_args.args[1] is Scene.BATTLE_PREPARE
        assert mock_apply.call_args.args[2] == "御魂/魂土"



# ---------------------------------------------------------------------------
# 4. QueueStore 持久化 & config_summary 展示
# ---------------------------------------------------------------------------
def test_queue_store_roundtrip_and_summary_with_preset_team(tmp_path: Path) -> None:
    tasks = [
        QueuedTask(
            task_type=TaskType.EXPLORATION,
            config=build_default_exploration_config(preset_team="探索/困28"),
            config_mode=ConfigMode.SIMPLE,
        ),
        QueuedTask(
            task_type=TaskType.REALM_RAID,
            config=build_default_realm_config(preset_team="突破队"),
            config_mode=ConfigMode.SIMPLE,
        ),
        QueuedTask(
            task_type=TaskType.SOUL_ZONE,
            config=build_default_soul_zone_config(
                dungeon=SoulDungeon.OROCHI, stage="悲鸣", preset_team="御魂/魂土20s"
            ),
            config_mode=ConfigMode.SIMPLE,
        ),
        QueuedTask(
            task_type=TaskType.SOUL_ZONE,
            config=build_default_soul_zone_config(
                dungeon=SoulDungeon.OROCHI, stage="神罚", preset_team=""
            ),
            config_mode=ConfigMode.SIMPLE,
        ),
    ]

    assert "阵容:探索/困28" in tasks[0].config_summary()
    assert "阵容:突破队" in tasks[1].config_summary()
    assert "阵容:御魂/魂土20s" in tasks[2].config_summary()
    assert "阵容:" not in tasks[3].config_summary()

    store = QueueStore(tmp_path / "queue.json")
    store.save(tasks, return_to_courtyard=False)
    loaded, ret_cy = store.load()
    assert ret_cy is False
    assert len(loaded) == 4
    assert isinstance(loaded[0].config, ExplorationConfig)
    assert loaded[0].config.preset_team == "探索/困28"
    assert isinstance(loaded[1].config, RealmRaidConfig)
    assert loaded[1].config.preset_team == "突破队"
    assert isinstance(loaded[2].config, SoulZoneConfig)
    assert loaded[2].config.preset_team == "御魂/魂土20s"
    assert isinstance(loaded[3].config, SoulZoneConfig)
    assert loaded[3].config.preset_team == ""


# ---------------------------------------------------------------------------
# 5. DSL 支持 preset_team（语法校验、执行、preset 继承、代码补全）
# ---------------------------------------------------------------------------
def test_dsl_preset_team_execution_and_completions() -> None:
    seen_exp: list[ExplorationConfig] = []
    seen_realm: list[RealmRaidConfig] = []
    seen_soul: list[SoulZoneConfig] = []

    def run_exp(cfg: ExplorationConfig) -> ExplorationStats:
        seen_exp.append(cfg)
        return ExplorationStats(chapters_completed=1, battles_completed=1)

    def run_realm(cfg: RealmRaidConfig) -> RealmRaidStats:
        seen_realm.append(cfg)
        return RealmRaidStats(battles_attempted=1, battles_won=1)

    def run_soul(cfg: SoulZoneConfig) -> SoulZoneStats:
        seen_soul.append(cfg)
        return SoulZoneStats(battles_completed=1)

    script = """\
exp_p = explore.preset(difficulty="hard", preset_team="探索/狗粮")
exp_p.run(chapters=1)
explore.run(chapters=1)
realm_raid.run(rounds=1, preset_team="突破/速刷")
realm_raid.run(rounds=1)
soul_zone.run(dungeon="orochi", stage="悲鸣", max_battles=2, preset_team="御魂/魂土")
soul_zone.run(dungeon="orochi", stage="神罚", max_battles=1)
"""
    validate_script(script)
    interp = ScriptInterpreter(
        run_exploration=run_exp,
        run_realm_raid=run_realm,
        run_soul_zone=run_soul,
    )
    interp.execute(script)

    assert [c.preset_team for c in seen_exp] == ["探索/狗粮", ""]
    assert [c.preset_team for c in seen_realm] == ["突破/速刷", ""]
    assert [c.preset_team for c in seen_soul] == ["御魂/魂土", ""]

    # Code completion checks
    for snippet in (
        "explore.run(pre",
        "realm_raid.run(pre",
        "soul_zone.run(pre",
    ):
        _, items = get_completions(snippet, 0, len(snippet), explicit=True)
        labels = [it.label for it in items]
        assert "preset_team=" in labels


def test_apply_battle_preset_exploration_scroll_settles_before_clicking() -> None:
    """滑动查找后列表存在惯性回弹时，应等待静止并刷新坐标，避免误点上方相邻阵容。"""
    from onmyoji.tasks.equip_souls import EquipSoulsStopReason

    layout = BATTLE_PRESET_LAYOUTS[Scene.EXPLORATION_STAGE]
    # frame 0: initial_screen(1); frame 1: group_scan(1); frame 2: team_scan(1 -> 触发下滑);
    # frame 3: 滑动后回弹瞬间(2 -> 探索偏高 y≈512); frame 4+: 静止后(3 -> 探索 y≈654)
    bot = _FakeBot(
        [
            _dummy_screen(1),
            _dummy_screen(1),
            _dummy_screen(1),
            _dummy_screen(2),
            _dummy_screen(3),
            _dummy_screen(3),
            _dummy_screen(3),
        ]
    )
    equipped = {"done": False}

    def fake_click(pt: Point, *args, **kwargs) -> None:
        bot.clicks.append(pt)
        if pt.x == layout.equip_icon_x and abs(pt.y - 654) <= 10:
            equipped["done"] = True

    bot.controller.click.side_effect = fake_click

    def fake_ocr(screen: np.ndarray, roi: tuple[Point, Point]):
        tag = int(screen[0, 0, 0])
        if roi == layout.group_roi:
            return [_FakeOCRItem("默认", _box(20, 40)), _FakeOCRItem("御魂", _box(20, 100))]
        if roi == layout.team_roi:
            if tag == 1:
                return [_FakeOCRItem("鬼兵演武", _box(40, 20))]
            if tag == 2:
                return [_FakeOCRItem("探索", _box(60, 215))]  # 285 + 227 = 512 (回弹中)
            if tag == 3:
                return [_FakeOCRItem("探索", _box(60, 357))]  # 285 + 369 = 654 (静止后)
        return []

    with (
        patch("onmyoji.tasks.battle_preset._ocr_roi", side_effect=fake_ocr),
        patch(
            "onmyoji.tasks.battle_preset.inspect_equip_toast",
            side_effect=lambda _: (
                EquipSoulsStopReason.ALREADY_EQUIPPED if equipped["done"] else None
            ),
        ),
    ):
        res = apply_battle_preset(
            bot,
            Scene.EXPLORATION_STAGE,
            "默认/探索",
            sleep_fn=lambda _: None,
        )

    assert res.applied is True
    assert res.matched_team == "探索"
    assert equipped["done"] is True
    equip_clicks = [pt for pt in bot.clicks if pt.x == layout.equip_icon_x]
    assert equip_clicks, "Expected an equip-icon click"
    assert abs(equip_clicks[0].y - 654) <= 10


def test_soul_zone_preset_without_deploy_button_uses_equip_icon_and_safe_dismiss() -> None:
    """御魂预设不满 5 人时无「出战」按钮且显示提示语，应忽略提示语、点击御魂图标并安全关闭弹窗。"""
    from onmyoji.tasks.battle_preset import inspect_battle_preset_deploy
    from onmyoji.tasks.equip_souls import EquipSoulsStopReason

    layout = BATTLE_PRESET_LAYOUTS[Scene.SOUL_ZONE_DETAIL]
    # 关闭弹窗坐标必须避开左侧层数列表（x<=310 含玖层）
    assert layout.dismiss_point.x >= 400

    # inspect_battle_preset_deploy 不得误匹配“预设队伍中式神数量必须满5人才能出战”
    with patch(
        "onmyoji.tasks.battle_preset._ocr_roi",
        return_value=[_FakeOCRItem("预设队伍中式神数量必须满5人才能出战", _box(10, 20))],
    ):
        assert inspect_battle_preset_deploy(_dummy_screen(1), Scene.SOUL_ZONE_DETAIL) is None

    state = {"equipped": False, "closed": False}

    class _UnderFiveBot(_FakeBot):
        def _click(self, pt: Point, *args, **kwargs) -> None:
            super()._click(pt, *args, **kwargs)
            if pt.x == layout.equip_icon_x:
                state["equipped"] = True
            elif pt == layout.dismiss_point:
                state["closed"] = True

    bot = _UnderFiveBot([_dummy_screen(0)] + [_dummy_screen(1)] * 12)

    def fake_ocr(screen: np.ndarray, roi: tuple[Point, Point]):
        tag = int(screen[0, 0, 0])
        if tag != 1 or state["closed"]:
            return []
        if roi == layout.group_roi:
            return [_FakeOCRItem("御魂", _box(20, 40)), _FakeOCRItem("日常", _box(20, 120))]
        if roi == layout.team_roi:
            return [_FakeOCRItem("魂土20s", _box(40, 80))]
        if roi == layout.deploy_roi:
            return [_FakeOCRItem("预设队伍中式神数量必须满5人才能出战", _box(10, 20))]
        return []

    with (
        patch("onmyoji.tasks.battle_preset._ocr_roi", side_effect=fake_ocr),
        patch(
            "onmyoji.tasks.battle_preset.inspect_equip_toast",
            side_effect=lambda _: (
                EquipSoulsStopReason.ALREADY_EQUIPPED if state["equipped"] else None
            ),
        ),
    ):
        res = apply_battle_preset(
            bot,
            Scene.SOUL_ZONE_DETAIL,
            "御魂/魂土20s",
            sleep_fn=lambda _: None,
        )

    assert res.applied is True
    assert res.matched_team == "魂土20s"
    assert state["equipped"] is True
    # 必须点击了御魂切换图标，且最后点击安全 dismiss_point 而非 (300, 450)
    assert any(pt.x == layout.equip_icon_x for pt in bot.clicks)
    assert bot.clicks[-1] == layout.dismiss_point
    assert Point(300, 450) not in bot.clicks

