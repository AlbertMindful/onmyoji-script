"""底层轨迹生成器、坐标映射、EvdevController 与 OCR 点击区域修复单元测试。"""

from __future__ import annotations

import io
import math
import random
import struct
from typing import Any, Optional

import numpy as np
import pytest

import onmyoji.bot as bot_module
from onmyoji.bot import Bot
from onmyoji.controller import (
    ABS_MT_POSITION_X,
    ABS_MT_POSITION_Y,
    ABS_MT_SLOT,
    ABS_MT_TRACKING_ID,
    ADBController,
    BTN_TOUCH,
    EV_ABS,
    EV_KEY,
    EV_SYN,
    EvdevConfig,
    EvdevController,
    SYN_REPORT,
    TouchCoordinateMapper,
    build_down_frame,
    build_move_frame,
    build_up_frame,
    create_controller,
    detect_device_is_64bit,
)
from onmyoji.ocr_engine import OcrResult, OcrTarget, RapidOcrEngine
from onmyoji.trajectory import sample_click, sample_swipe
from onmyoji.types.ocr_template import OcrTemplate
from onmyoji.types.scene import SceneElement
from onmyoji.types.types import Point, Size


def _unpack_events(raw: bytes, *, is_64bit: bool = True) -> list[tuple[int, int, int]]:
    fmt = "<QQHHi" if is_64bit else "<IIHHi"
    rec_size = struct.calcsize(fmt)
    assert len(raw) % rec_size == 0
    events: list[tuple[int, int, int]] = []
    for off in range(0, len(raw), rec_size):
        _sec, _usec, ev_type, code, value = struct.unpack_from(fmt, raw, off)
        events.append((ev_type, code, value))
    return events


class _FakePipeProcess:
    """模拟持久化 `adb shell cat > /dev/input/event1` 子进程。"""

    def __init__(self, *, fail_on_write_index: Optional[int] = None) -> None:
        self.buffer = io.BytesIO()
        self.write_count = 0
        self.fail_on_write_index = fail_on_write_index
        self.closed = False
        self.terminated = False
        self._proc = self

        parent = self

        class _StdinProxy:
            def write(self, data: bytes) -> int:
                parent.write_count += 1
                if (
                    parent.fail_on_write_index is not None
                    and parent.write_count == parent.fail_on_write_index
                ):
                    raise BrokenPipeError("simulated broken pipe")
                return parent.buffer.write(data)

            def flush(self) -> None:
                pass

            def close(self) -> None:
                parent.closed = True

        self.stdin = _StdinProxy()

    def poll(self) -> Optional[int]:
        return 1 if self.closed or self.terminated else None

    def terminate(self) -> None:
        self.terminated = True

    def wait(self, timeout: Optional[float] = None) -> int:
        return 0

    def kill(self) -> None:
        self.terminated = True


class _FakeAdbDevice:
    def __init__(self, arch: str = "aarch64", serial: str = "127.0.0.1:16384") -> None:
        self.arch = arch
        self.serial = serial
        self.shell_calls: list[str] = []

    def shell(self, cmd: str) -> str:
        self.shell_calls.append(cmd)
        if cmd.strip() == "uname -m":
            return self.arch
        return ""


# =============================================================================
# 1. 轨迹生成器测试（点击 + 贝塞尔滑动）
# =============================================================================


def test_sample_click_gaussian_clamp_press_duration_and_micro_drift() -> None:
    rng = random.Random(42)
    center = Point(500, 300)
    area = Size(height=40, width=80)

    samples = [sample_click(center, area, rng=rng) for _ in range(300)]

    xs = [s.down_point.x for s in samples]
    ys = [s.down_point.y for s in samples]
    presses = [s.press_duration_ms for s in samples]

    # 所有落点与抬起点严格在可点击区域内
    for s in samples:
        assert center.x - 40 <= s.down_point.x <= center.x + 40
        assert center.y - 20 <= s.down_point.y <= center.y + 20
        assert center.x - 40 <= s.up_point.x <= center.x + 40
        assert center.y - 20 <= s.up_point.y <= center.y + 20
        assert 45 <= s.press_duration_ms <= 130
        drift = math.hypot(s.up_point.x - s.down_point.x, s.up_point.y - s.down_point.y)
        assert drift <= 2.9

    # 均值应接近中心，按压均值接近 75ms
    assert abs(sum(xs) / len(xs) - center.x) < 4.0
    assert abs(sum(ys) / len(ys) - center.y) < 3.0
    assert 68.0 <= sum(presses) / len(presses) <= 82.0
    # 存在真实的抬起微漂移
    assert any(s.up_point != s.down_point for s in samples)


def test_sample_swipe_bezier_arc_ease_in_out_and_end_hold() -> None:
    rng = random.Random(2026)
    start = Point(200, 450)
    end = Point(1200, 450)
    traj = sample_swipe(start, end, duration=0.45, easing="ease_in_out", rng=rng)

    pts = traj.points
    assert len(pts) >= 25
    assert (pts[0].x, pts[0].y) == (start.x, start.y)
    assert (pts[-1].x, pts[-1].y) == (end.x, end.y)
    assert pts[0].timestamp_ms == 0.0
    assert abs(pts[-1].timestamp_ms - 450.0) < 1e-6
    assert 20 <= traj.end_hold_ms <= 50

    # 相邻点时间间隔在 8~16ms 之间随机抖动（最后一段允许略短/略长收尾）
    dts = [pts[i + 1].timestamp_ms - pts[i].timestamp_ms for i in range(len(pts) - 1)]
    for dt in dts[:-1]:
        assert 8.0 <= dt <= 16.0
    assert len({round(dt, 2) for dt in dts[:-1]}) > 3

    # 贝塞尔法线偏移：水平滑动在 Y 轴应形成明显自然弧度（5%~15% 距离内）
    max_y_dev = max(abs(p.y - 450) for p in pts)
    assert max_y_dev >= 20

    # 两头密、中间疏：中间段步进距离应显著大于首尾段步进距离
    step_dists = [
        math.hypot(pts[i + 1].x - pts[i].x, pts[i + 1].y - pts[i].y)
        for i in range(len(pts) - 1)
    ]
    edge_avg = (sum(step_dists[:3]) + sum(step_dists[-3:])) / 6.0
    mid = len(step_dists) // 2
    mid_avg = sum(step_dists[mid - 2 : mid + 2]) / 4.0
    assert mid_avg > edge_avg * 2.0


def test_sample_swipe_ease_out_mode() -> None:
    rng = random.Random(7)
    traj = sample_swipe(Point(100, 100), Point(100, 700), duration=0.3, easing="ease_out", rng=rng)
    pts = traj.points
    step_dists = [
        math.hypot(pts[i + 1].x - pts[i].x, pts[i + 1].y - pts[i].y)
        for i in range(len(pts) - 1)
    ]
    # Ease-out：起手快、收尾慢
    assert sum(step_dists[:3]) > sum(step_dists[-3:]) * 2.0


# =============================================================================
# 2. 横竖屏坐标映射与 input_event 二进制封包测试
# =============================================================================


@pytest.mark.parametrize(
    ("rotation", "pt", "expected"),
    [
        # rotation=90: (1600x900) -> (900x1600), rx = 900 - y, ry = x
        (90, Point(0, 0), (900, 0)),
        (90, Point(1600, 0), (900, 1600)),
        (90, Point(0, 900), (0, 0)),
        (90, Point(800, 450), (450, 800)),
        # rotation=270: rx = y, ry = 1600 - x
        (270, Point(0, 0), (0, 1600)),
        (270, Point(1600, 900), (900, 0)),
        (270, Point(800, 450), (450, 800)),
        # rotation=0: 直接等比映射
        (0, Point(800, 450), (450, 800)),
        (0, Point(1600, 900), (900, 1600)),
    ],
)
def test_coordinate_mapper_rotations_and_clamp(
    rotation: int, pt: Point, expected: tuple[int, int]
) -> None:
    mapper = TouchCoordinateMapper(rotation=rotation)  # type: ignore[arg-type]
    assert mapper.map_point(pt) == expected
    # 越界输入自动 Clamp 到设备有效范围
    rx, ry = mapper.map_point(Point(-50, 5000))
    assert 0 <= rx <= 900
    assert 0 <= ry <= 1600


def test_sample_click_session_bias_shifts_centroid_and_clamps() -> None:
    rng = random.Random(123)
    center = Point(500, 300)
    area = Size(height=100, width=200)
    samples = [
        sample_click(center, area, session_bias=(0.18, -0.18), rng=rng)
        for _ in range(400)
    ]
    avg_x = sum(s.down_point.x for s in samples) / len(samples)
    avg_y = sum(s.down_point.y for s in samples) / len(samples)
    # 重心向右下/右上偏移，且全部落点严格在边界内
    assert avg_x > center.x + 20.0
    assert avg_y < center.y - 10.0
    for s in samples:
        assert center.x - 100 <= s.down_point.x <= center.x + 100
        assert center.y - 50 <= s.down_point.y <= center.y + 50
        assert center.x - 100 <= s.up_point.x <= center.x + 100
        assert center.y - 50 <= s.up_point.y <= center.y + 50


def test_input_event_binary_packing_64bit_and_32bit() -> None:
    down_64 = build_down_frame(450, 800, tracking_id=1, slot=0, is_64bit=True)
    assert len(down_64) == 6 * 24
    # 验证 tv_sec / tv_usec 均为 0，交由内核填充真实时间戳
    for off in range(0, len(down_64), 24):
        sec, usec, _et, _code, _val = struct.unpack_from("<QQHHi", down_64, off)
        assert sec == 0 and usec == 0
    assert _unpack_events(down_64, is_64bit=True) == [
        (EV_ABS, ABS_MT_SLOT, 0),
        (EV_ABS, ABS_MT_TRACKING_ID, 1),
        (EV_KEY, BTN_TOUCH, 1),
        (EV_ABS, ABS_MT_POSITION_X, 450),
        (EV_ABS, ABS_MT_POSITION_Y, 800),
        (EV_SYN, SYN_REPORT, 0),
    ]

    move_32 = build_move_frame(460, 810, is_64bit=False)
    assert len(move_32) == 3 * 16
    assert _unpack_events(move_32, is_64bit=False) == [
        (EV_ABS, ABS_MT_POSITION_X, 460),
        (EV_ABS, ABS_MT_POSITION_Y, 810),
        (EV_SYN, SYN_REPORT, 0),
    ]

    up_custom = build_up_frame(up_tracking_id=50000, is_64bit=True)
    assert _unpack_events(up_custom, is_64bit=True) == [
        (EV_ABS, ABS_MT_TRACKING_ID, 50000),
        (EV_KEY, BTN_TOUCH, 0),
        (EV_SYN, SYN_REPORT, 0),
    ]

    assert detect_device_is_64bit(_FakeAdbDevice("aarch64")) is True
    assert detect_device_is_64bit(_FakeAdbDevice("x86_64")) is True
    assert detect_device_is_64bit(_FakeAdbDevice("armv7l")) is False
    assert detect_device_is_64bit(_FakeAdbDevice("i686")) is False


# =============================================================================
# 3. EvdevController 持久化通道、断线重连、防卡按与降级兜底测试
# =============================================================================


def test_evdev_controller_click_and_swipe_reuse_single_pipe() -> None:
    dev = _FakeAdbDevice("aarch64")
    pipes: list[_FakePipeProcess] = []
    clock = [0.0]

    def _sleep(sec: float) -> None:
        clock[0] += sec

    def _factory(cmd: list[str]) -> _FakePipeProcess:
        assert "cat > /dev/input/event1" in cmd[-1]
        p = _FakePipeProcess()
        pipes.append(p)
        return p

    ctrl = EvdevController(
        dev,  # type: ignore[arg-type]
        rotation=90,
        up_tracking_id=-1,
        pipe_factory=_factory,
        sleep_fn=_sleep,
        time_fn=lambda: clock[0],
        rng=random.Random(101),
    )
    clicked = ctrl.click(Point(800, 450), Size(height=40, width=80))
    assert 760 <= clicked.x <= 840
    assert 430 <= clicked.y <= 470

    ctrl.swipe(Point(300, 450), Point(1100, 450), duration=0.25)

    # 整个 click + swipe 全程复用同一条持久化通道，且未在滑动中调用 device.shell("sendevent")
    assert len(pipes) == 1
    assert dev.shell_calls == ["uname -m"]

    events = _unpack_events(pipes[0].buffer.getvalue(), is_64bit=True)
    # 至少有 2 次 DOWN (BTN_TOUCH=1) 与 2 次 UP (BTN_TOUCH=0, TRACKING_ID=-1)
    assert events.count((EV_KEY, BTN_TOUCH, 1)) == 2
    assert events.count((EV_KEY, BTN_TOUCH, 0)) == 2
    assert events.count((EV_ABS, ABS_MT_TRACKING_ID, -1)) == 2
    ctrl.close()


def test_evdev_controller_sends_up_on_interruption_to_prevent_stuck_touch() -> None:
    dev = _FakeAdbDevice("aarch64")
    pipe = _FakePipeProcess()

    def _abort_sleep(_sec: float) -> None:
        raise RuntimeError("user aborted mid-touch")

    ctrl = EvdevController(
        dev,  # type: ignore[arg-type]
        pipe_factory=lambda _cmd: pipe,
        sleep_fn=_abort_sleep,
        rng=random.Random(9),
    )

    with pytest.raises(RuntimeError, match="user aborted mid-touch"):
        ctrl.click(Point(800, 450), Size(height=30, width=60))

    events = _unpack_events(pipe.buffer.getvalue(), is_64bit=True)
    assert (EV_KEY, BTN_TOUCH, 1) in events
    # 即使中途抛出非 OSError 异常，也必须补发 UP 防止卡按
    assert events[-3:] == [
        (EV_ABS, ABS_MT_TRACKING_ID, -1),
        (EV_KEY, BTN_TOUCH, 0),
        (EV_SYN, SYN_REPORT, 0),
    ]
    ctrl.close()


def test_evdev_controller_reconnects_and_falls_back_to_adb() -> None:
    dev = _FakeAdbDevice("aarch64")
    created: list[_FakePipeProcess] = []

    def _factory_reconnect(_cmd: list[str]) -> _FakePipeProcess:
        # 第一次建连首次写入断管，第二次重连成功
        fail_idx = 1 if len(created) == 0 else None
        p = _FakePipeProcess(fail_on_write_index=fail_idx)
        created.append(p)
        return p

    ctrl = EvdevController(
        dev,  # type: ignore[arg-type]
        pipe_factory=_factory_reconnect,
        sleep_fn=lambda _: None,
        rng=random.Random(3),
    )
    ctrl.click(Point(500, 300), Size(height=30, width=60))
    assert len(created) == 2
    assert dev.shell_calls == ["uname -m"]  # 重连成功，无需降级
    ctrl.close()

    # 若通道彻底不可用，则自动降级到 ADBController 的 input swipe
    dev2 = _FakeAdbDevice("aarch64")
    ctrl2 = EvdevController(
        dev2,  # type: ignore[arg-type]
        pipe_factory=lambda _cmd: _FakePipeProcess(fail_on_write_index=1),
        sleep_fn=lambda _: None,
        rng=random.Random(3),
        auto_fallback=True,
    )
    ctrl2.swipe(Point(200, 400), Point(900, 400), duration=0.3)
    assert any(cmd.startswith("input swipe ") for cmd in dev2.shell_calls)
    ctrl2.close()


def test_evdev_tracking_id_monotonic_and_wraps_65535() -> None:
    dev = _FakeAdbDevice("aarch64")
    cfg = EvdevConfig(tracking_id_min=1, tracking_id_max=65535)
    ctrl = EvdevController(
        dev,  # type: ignore[arg-type]
        config=cfg,
        pipe_factory=lambda _cmd: _FakePipeProcess(),
        sleep_fn=lambda _: None,
    )
    assert ctrl._next_tracking_id() == 1
    assert ctrl._next_tracking_id() == 2
    ctrl._tracking_id = 65535
    assert ctrl._next_tracking_id() == 65535
    assert ctrl._next_tracking_id() == 1
    ctrl.close()


def test_create_controller_factory_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    dev = _FakeAdbDevice("aarch64")
    monkeypatch.setenv("ONMYOJI_TOUCH_BACKEND", "evdev")
    monkeypatch.setenv("ONMYOJI_TOUCH_ROTATION", "270")
    c1 = create_controller(dev)  # type: ignore[arg-type]
    assert isinstance(c1, EvdevController)
    assert c1.mapper.rotation == 270
    c1.close()

    c_cfg = create_controller(dev, config=EvdevConfig(rotation=0, up_tracking_id=50000))  # type: ignore[arg-type]
    assert isinstance(c_cfg, EvdevController)
    assert c_cfg.mapper.rotation == 0
    assert c_cfg.up_tracking_id == 50000
    c_cfg.close()

    monkeypatch.setenv("ONMYOJI_TOUCH_BACKEND", "adb")
    c2 = create_controller(dev)  # type: ignore[arg-type]
    assert isinstance(c2, ADBController)


# =============================================================================
# 4. Bug 2 修复验证：OCR 点击区域使用真实文字 bbox + ROI 偏移
# =============================================================================


def test_ocr_click_uses_real_text_bbox_instead_of_full_screen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FakeRapid:
        def __call__(self, _img: np.ndarray):
            # 在 ROI 裁剪图内识别到一个 80x28 的文字框
            return [([[[10.0, 12.0], [90.0, 12.0], [90.0, 40.0], [10.0, 40.0]], "挑战", 0.98])], None

    import onmyoji.ocr_engine as ocr_mod

    monkeypatch.setattr(ocr_mod, "RapidOCR", lambda: _FakeRapid())
    engine = RapidOcrEngine()

    roi = (Point(100, 200), Point(300, 320))
    screen = np.zeros((900, 1600, 3), dtype=np.uint8)
    matched = engine.find_text_box(OcrTarget("挑战", roi, True), screen)
    assert matched == (Point(150, 226), Size(height=28, width=80))

    clicks: list[tuple[Point, Size]] = []

    class _FakeCtrl:
        def click(self, x: Point, area: Size) -> Point:
            clicks.append((x, area))
            return x

        def swipe(self, start: Point, end: Point, duration: float = 0.5) -> None:
            pass

    class _FakeCap:
        def capture(self) -> np.ndarray:
            return screen

    monkeypatch.setattr(bot_module, "ocr", engine)
    monkeypatch.setattr(
        bot_module,
        "TEMPLATES",
        {SceneElement.LABEL_PRESET: OcrTemplate(roi=roi)},
    )
    bot = Bot(_FakeCap(), _FakeCtrl())
    pt = bot._click_text_on_current_screen("挑战", SceneElement.LABEL_PRESET, screen=screen)
    assert pt == Point(150, 226)
    assert clicks == [(Point(150, 226), Size(height=28, width=80))]
