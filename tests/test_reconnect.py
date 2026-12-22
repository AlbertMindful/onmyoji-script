"""网络卡顿「正在连接......」遮罩识别与全局暂停等待机制单元测试。"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from onmyoji.assets.path import AssetsPath
from onmyoji.bot import Bot
from onmyoji.types.scene import Scene, SceneElement
from onmyoji.types.types import Point, Size


class _DummyController:
    def __init__(self) -> None:
        self.clicks: list[tuple[Point, Size]] = []

    def click(self, center: Point, size: Size) -> Point:
        self.clicks.append((center, size))
        return center


class _SeqCapturer:
    def __init__(self, frames: list[np.ndarray]) -> None:
        self._frames = frames
        self.calls = 0

    def capture(self) -> np.ndarray:
        idx = min(self.calls, len(self._frames) - 1)
        self.calls += 1
        return self._frames[idx]


def _make_reconnecting_frame() -> np.ndarray:
    """用正式模板在 1600x900 暗化背景中央合成一帧「正在连接......」画面（不依赖 captures/ 外部文件）。"""
    base = cv2.imread(str(AssetsPath.EXPLORATION_STAGE))
    assert base is not None
    dimmed = (base.astype(np.float32) * 0.45).astype(np.uint8)
    tmpl = cv2.imread(str(AssetsPath.LABEL_RECONNECTING))
    assert tmpl is not None
    h, w = tmpl.shape[:2]
    y1, x1 = 428, 775
    dimmed[y1 : y1 + h, x1 : x1 + w] = tmpl
    return dimmed


def test_is_reconnecting_detects_overlay_and_ignores_normal_scenes() -> None:
    reconn = _make_reconnecting_frame()
    bot = Bot(_SeqCapturer([reconn]), _DummyController(), sleep_fn=lambda _: None)  # type: ignore[arg-type]

    assert bot.is_reconnecting(reconn) is True

    # 若本地存在真实重连截图，一并验证（并测试抹掉右侧省略号仍能稳定识别）
    real_snap = Path("captures/snap_20261222_205452_422.png")
    if real_snap.is_file():
        real_img = cv2.imread(str(real_snap))
        assert real_img is not None
        assert bot.is_reconnecting(real_img) is True
        no_dots = real_img.copy()
        no_dots[428:476, 890:960] = (180, 190, 200)
        assert bot.is_reconnecting(no_dots) is True

    # 正常游戏场景不应误报为重连
    for asset in (
        AssetsPath.COURTYARD_EXPANDED,
        AssetsPath.EXPLORATION_STAGE,
        AssetsPath.SOUL_ZONE_DETAIL,
        AssetsPath.REALM,
    ):
        normal_img = cv2.imread(str(asset))
        assert normal_img is not None
        assert bot.is_reconnecting(normal_img) is False


def test_detect_current_scene_waits_for_reconnect_before_returning() -> None:
    reconn = _make_reconnecting_frame()
    stage = cv2.imread(str(AssetsPath.EXPLORATION_STAGE))
    assert stage is not None

    capturer = _SeqCapturer([reconn, reconn, stage, stage])
    controller = _DummyController()
    events: list[bool] = []
    sleeps: list[float] = []

    bot = Bot(
        capturer,  # type: ignore[arg-type]
        controller,  # type: ignore[arg-type]
        sleep_fn=sleeps.append,
        reconnect_poll_interval=0.5,
        reconnect_settle_delay=0.2,
        on_reconnecting=lambda waiting, _: events.append(waiting),
    )

    scene, frame = bot.detect_current_scene()
    assert scene == Scene.EXPLORATION_STAGE
    assert frame is stage
    assert controller.clicks == []
    assert events == [True, False]
    assert len(sleeps) >= 2


def test_click_scene_element_waits_for_reconnect_and_clicks_recovered_frame() -> None:
    reconn = _make_reconnecting_frame()
    courtyard = cv2.imread(str(AssetsPath.COURTYARD_EXPANDED))
    assert courtyard is not None

    capturer = _SeqCapturer([reconn, courtyard, courtyard])
    controller = _DummyController()
    bot = Bot(
        capturer,  # type: ignore[arg-type]
        controller,  # type: ignore[arg-type]
        sleep_fn=lambda _: None,
        reconnect_poll_interval=0.1,
        reconnect_settle_delay=0.0,
    )

    # 传入重连中的画面时，不会盲点，而是等恢复后再在新画面上匹配并点击
    pt = bot.click_scene_element(SceneElement.BTN_EXPLORATION, screen=reconn)
    assert isinstance(pt, Point)
    assert len(controller.clicks) == 1


def test_wait_for_scene_extends_timeout_during_reconnect() -> None:
    reconn = _make_reconnecting_frame()
    stage = cv2.imread(str(AssetsPath.EXPLORATION_STAGE))
    assert stage is not None

    class _Clock:
        def __init__(self) -> None:
            self.now = 0.0

        def time(self) -> float:
            return self.now

        def sleep(self, dt: float) -> None:
            self.now += dt

    clock = _Clock()
    # 模拟重连耗时 6 秒（超过 wait_for_scene 的 3 秒超时），恢复后应正常通过而非抛 TimeoutError
    frames = [reconn] * 6 + [stage, stage]
    capturer = _SeqCapturer(frames)
    bot = Bot(
        capturer,  # type: ignore[arg-type]
        _DummyController(),  # type: ignore[arg-type]
        sleep_fn=clock.sleep,
        time_fn=clock.time,
        reconnect_poll_interval=1.0,
        reconnect_settle_delay=0.2,
    )

    bot.wait_for_scene(Scene.EXPLORATION_STAGE, timeout=3.0, interval=0.2)
    assert clock.now >= 6.0
