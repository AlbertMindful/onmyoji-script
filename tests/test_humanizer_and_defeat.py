from __future__ import annotations

import random

import cv2
import numpy as np
import pytest

from onmyoji.assets.path import AssetsPath
from onmyoji.bot import Bot
from onmyoji.humanizer import HumanBehaviorGuard, HumanPacingConfig
from onmyoji.tasks.exploration import _SETTLEMENT_ZONES as EXP_SETTLEMENT_ZONES
from onmyoji.tasks.realm_raid import (
    RealmRaidConfig,
    RealmRaidRunner,
    _SETTLEMENT_ZONES as REALM_SETTLEMENT_ZONES,
)
from onmyoji.types.scene import Scene, SceneElement
from onmyoji.types.types import Point, Size


def test_human_behavior_guard_fatigue_micro_and_long_breaks() -> None:
    clock = {"t": 0.0}

    def now() -> float:
        return clock["t"]

    slept: list[float] = []
    statuses: list[str] = []

    def fake_sleep(sec: float) -> None:
        slept.append(sec)
        clock["t"] += sec

    guard = HumanBehaviorGuard(
        HumanPacingConfig(
            enabled=True,
            work_block_minutes=(20.0, 20.0),
            long_break_seconds=(120.0, 120.0),
            micro_break_interval_minutes=(8.0, 8.0),
            micro_break_seconds=(10.0, 10.0),
            fatigue_max_scale=1.30,
            delay_jitter=0.0,
            task_transition_seconds=(3.0, 3.0),
            min_elapsed_for_transition=5.0,
        ),
        time_fn=now,
        rng=random.Random(42),
    )

    assert guard.fatigue_scale == 1.0
    assert guard.scale_delay(0.0) == 0.0
    assert guard.scale_delay(10.0) == 10.0
    assert guard.task_transition_pause(fake_sleep) == 0.0

    # 运行 8 分钟后，非安全点不休息，进入安全点立刻触发短停顿 10s
    clock["t"] = 8.0 * 60.0
    assert guard.fatigue_scale > 1.10
    assert guard.maybe_take_break(fake_sleep, is_safe_point=False) == 0.0
    micro = guard.maybe_take_break(
        fake_sleep, on_status=statuses.append, is_safe_point=True
    )
    assert micro == 10.0
    assert guard.micro_breaks_taken == 1
    assert any("拟人短停顿" in s for s in statuses)

    # 运行满 20 分钟触发长休整 120s，休整后疲劳倍率重置为 1.0
    clock["t"] = 20.0 * 60.0 + 15.0
    assert guard.fatigue_scale >= 1.29
    long_rest = guard.maybe_take_break(
        fake_sleep, on_status=statuses.append, is_safe_point=True
    )
    assert long_rest == 120.0
    assert guard.long_breaks_taken == 1
    assert guard.fatigue_scale == 1.0
    assert any("拟人休整中" in s for s in statuses)

    # 多任务切换缓冲在运行超过 5s 后生效
    trans = guard.task_transition_pause(fake_sleep, on_status=statuses.append)
    assert trans == 3.0
    assert any("任务切换缓冲" in s for s in statuses)


def test_settlement_zones_avoid_defeat_screen_buttons() -> None:
    """确认所有结算点击区域完全避开战斗失败界面中部的三个按钮区域 (x=340..1260, y=500..750)。"""
    for zones in (REALM_SETTLEMENT_ZONES, EXP_SETTLEMENT_ZONES):
        for center, size in zones:
            x1 = center.x - size.width // 2
            x2 = center.x + size.width // 2
            y1 = center.y - size.height // 2
            y2 = center.y + size.height // 2
            overlaps_x = not (x2 < 340 or x1 > 1260)
            overlaps_y = not (y2 < 500 or y1 > 750)
            assert not (overlaps_x and overlaps_y), (
                f"结算点击区 ({x1}..{x2}, {y1}..{y2}) 与失败界面按钮重叠"
            )


def test_realm_raid_handle_battle_cancels_retry_popup_on_real_screenshot() -> None:
    """用真实失败「是否再次挑战？」弹窗截图验证自动点击「取消」并退出回到结界突破。"""
    popup_img = cv2.imread("captures/snap_20261221_162557_759.png")
    if popup_img is None:
        pytest.skip("缺少 captures/snap_20261221_162557_759.png 临时截图")
    realm_img = cv2.imread(str(AssetsPath.REALM))
    assert realm_img is not None

    state = {"cancelled": False}
    clicks: list[Point] = []

    class _Cap:
        def capture(self) -> np.ndarray:
            return realm_img if state["cancelled"] else popup_img

    class _Ctrl:
        def click(self, x: Point, area: Size) -> Point:
            clicks.append(x)
            if abs(x.x - 658) <= 30 and abs(x.y - 550) <= 25:
                state["cancelled"] = True
            return x

    bot = Bot(_Cap(), _Ctrl())  # type: ignore[arg-type]
    assert bot.exists_scene_element(SceneElement.BTN_BATTLE_RETRY_CANCEL)

    runner = RealmRaidRunner(
        bot,
        RealmRaidConfig(
            action_delay_range=(0.0, 0.0),
            settle_delay_range=(0.0, 0.0),
            poll_interval=0.0,
            settlement_idle_ticks=1,
            battle_timeout=10.0,
        ),
        sleep_fn=lambda _: None,
    )
    end_scene = runner._handle_battle()
    assert end_scene == Scene.REALM_RAID
    assert state["cancelled"] is True
    assert len(clicks) == 1
    assert abs(clicks[0].x - 658) <= 15
    assert abs(clicks[0].y - 550) <= 15


def test_battle_defeat_scene_registered_and_auto_dismissed_on_navigate() -> None:
    """两类战斗失败截图均识别为 Scene.BATTLE_DEFEAT，且直接从失败界面导航可自动退场。"""
    defeat_plain = cv2.imread("captures/snap_20261221_163612_358.png")
    defeat_popup = cv2.imread("captures/snap_20261221_162557_759.png")
    if defeat_plain is None or defeat_popup is None:
        pytest.skip("缺少 captures/ 战斗失败临时截图")
    realm_img = cv2.imread(str(AssetsPath.REALM))
    assert realm_img is not None

    # 1. 验证两类失败场景都能稳定识别为 Scene.BATTLE_DEFEAT
    class _StaticCap:
        def __init__(self, frame: np.ndarray) -> None:
            self._frame = frame

        def capture(self) -> np.ndarray:
            return self._frame

    class _DummyCtrl:
        def click(self, x: Point, area: Size) -> Point:
            return x

    bot_plain = Bot(_StaticCap(defeat_plain), _DummyCtrl())  # type: ignore[arg-type]
    assert bot_plain.detect_current_scene()[0] == Scene.BATTLE_DEFEAT

    bot_popup = Bot(_StaticCap(defeat_popup), _DummyCtrl())  # type: ignore[arg-type]
    assert bot_popup.detect_current_scene()[0] == Scene.BATTLE_DEFEAT

    # 2. 验证从无再次挑战的失败界面直接 navigate_to(Scene.REALM_RAID) 会自动点边缘安全区退出
    state = {"dismissed": False}
    clicks: list[Point] = []

    class _RecoverCap:
        def capture(self) -> np.ndarray:
            return realm_img if state["dismissed"] else defeat_plain

    class _RecoverCtrl:
        def click(self, x: Point, area: Size) -> Point:
            clicks.append(x)
            state["dismissed"] = True
            return x

    bot_recover = Bot(_RecoverCap(), _RecoverCtrl())  # type: ignore[arg-type]
    bot_recover.navigate_to(Scene.REALM_RAID)
    assert state["dismissed"] is True
    assert len(clicks) == 1
    # 确认点击落在边缘安全区而非中部三个按钮区
    x, y = clicks[0].x, clicks[0].y
    assert not (340 <= x <= 1260 and 500 <= y <= 750)

