"""底层触控控制器模块。

提供统一 `Controller` 协议及两种实现：
1. `ADBController`：基于 `adb shell input swipe` 的通用兜底实现；
2. `EvdevController`：通过持久化 `adb shell "cat > /dev/input/event1"` 二进制管道
   直接写入 Linux `input_event` 结构体，支持 10~15ms 高帧率贝塞尔滑动、横竖屏坐标映射、
   断线自动重连、异常自动补发 UP 防卡按，以及不可用时无缝降级至 `ADBController`。
"""

from __future__ import annotations

from dataclasses import dataclass
import os
import random
import struct
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Literal, Optional, Protocol, Sequence

import adbutils

from onmyoji.device import ensure_adb_executable
from onmyoji.logger import get_logger
from onmyoji.trajectory import ClickSample, EasingMode, sample_click, sample_swipe
from onmyoji.types.types import Point, Size

logger = get_logger(__name__)

# Linux input event 常量
EV_SYN: int = 0
SYN_REPORT: int = 0

EV_KEY: int = 1
BTN_TOUCH: int = 330

EV_ABS: int = 3
ABS_MT_SLOT: int = 47
ABS_MT_POSITION_X: int = 53
ABS_MT_POSITION_Y: int = 54
ABS_MT_TRACKING_ID: int = 57

Rotation = Literal[0, 90, 270]

_STRUCT_EVENT_64 = struct.Struct("<QQHHi")
_STRUCT_EVENT_32 = struct.Struct("<IIHHi")


@dataclass(frozen=True)
class EvdevConfig:
    """底层 `/dev/input/eventX` 触控控制器配置。"""

    device_node: str = "/dev/input/event1"
    rotation: Rotation = 90
    screen_size: tuple[int, int] = (1600, 900)
    device_size: tuple[int, int] = (900, 1600)
    up_tracking_id: int = -1
    mt_slot: int = 0
    tracking_id_min: int = 1
    tracking_id_max: int = 65535
    easing: EasingMode = "ease_in_out"
    is_64bit: Optional[bool] = None
    auto_fallback: bool = True
    reconnect_attempts: int = 2


class Controller(Protocol):
    def click(self, x: Point, clickable_area: Size) -> Point:
        """在单击x点"""
        ...

    def swipe(self, start: Point, end: Point, duration: float = 0.5):
        """从start滑动到end,耗时duration"""
        ...


@dataclass(frozen=True)
class TouchCoordinateMapper:
    """将游戏画面坐标映射到 `/dev/input/eventX` 原始触控坐标系。

    默认针对横屏 `1600x900` 画面映射到竖屏基准 `900x1600` 触控节点，
    支持通过 `rotation`（`0 | 90 | 270`）按模拟器实测方向校准。
    """

    screen_width: int = 1600
    screen_height: int = 900
    device_width: int = 900
    device_height: int = 1600
    rotation: Rotation = 90

    def __post_init__(self) -> None:
        if self.rotation not in (0, 90, 270):
            raise ValueError(f"Unsupported rotation: {self.rotation!r} (expected 0, 90, or 270)")
        if self.screen_width <= 0 or self.screen_height <= 0:
            raise ValueError("screen_width and screen_height must be positive")
        if self.device_width <= 0 or self.device_height <= 0:
            raise ValueError("device_width and device_height must be positive")

    def map_point(self, point: Point) -> tuple[int, int]:
        """将屏幕逻辑坐标 `(sx, sy)` 映射为原始触控坐标 `(rx, ry)` 并做边界 Clamp。"""
        sx = max(0.0, min(float(point.x), float(self.screen_width)))
        sy = max(0.0, min(float(point.y), float(self.screen_height)))

        if self.rotation == 0:
            rx = (sx / self.screen_width) * self.device_width
            ry = (sy / self.screen_height) * self.device_height
        elif self.rotation == 90:
            # 标准横屏（逆时针 90°）：屏幕 X -> 设备 Y，屏幕 Y -> 设备反方向 X
            rx = (1.0 - sy / self.screen_height) * self.device_width
            ry = (sx / self.screen_width) * self.device_height
        else:  # rotation == 270
            # 反向横屏（顺时针 90° / 逆时针 270°）：屏幕 Y -> 设备 X，屏幕 X -> 设备反方向 Y
            rx = (sy / self.screen_height) * self.device_width
            ry = (1.0 - sx / self.screen_width) * self.device_height

        clamped_x = max(0, min(self.device_width, int(round(rx))))
        clamped_y = max(0, min(self.device_height, int(round(ry))))
        return clamped_x, clamped_y


def pack_input_event(
    event_type: int,
    code: int,
    value: int,
    *,
    is_64bit: bool = True,
    sec: int = 0,
    usec: int = 0,
) -> bytes:
    """打包单条 Linux `struct input_event` 二进制记录。"""
    packer = _STRUCT_EVENT_64 if is_64bit else _STRUCT_EVENT_32
    return packer.pack(int(sec), int(usec), int(event_type), int(code), int(value))


def pack_input_events(
    events: Sequence[tuple[int, int, int]],
    *,
    is_64bit: bool = True,
    sec: int = 0,
    usec: int = 0,
) -> bytes:
    """批量打包多条 `(type, code, value)` 事件为单次写入字节块。"""
    packer = _STRUCT_EVENT_64 if is_64bit else _STRUCT_EVENT_32
    return b"".join(
        packer.pack(int(sec), int(usec), int(et), int(code), int(val))
        for et, code, val in events
    )


def build_down_frame(
    rx: int,
    ry: int,
    *,
    tracking_id: int = 1,
    slot: int = 0,
    is_64bit: bool = True,
) -> bytes:
    """构造多点触控 DOWN 帧字节序列（显式发送 ABS_MT_SLOT 防止手动点击残留状态）。"""
    return pack_input_events(
        (
            (EV_ABS, ABS_MT_SLOT, slot),
            (EV_ABS, ABS_MT_TRACKING_ID, tracking_id),
            (EV_KEY, BTN_TOUCH, 1),
            (EV_ABS, ABS_MT_POSITION_X, rx),
            (EV_ABS, ABS_MT_POSITION_Y, ry),
            (EV_SYN, SYN_REPORT, 0),
        ),
        is_64bit=is_64bit,
    )


def build_move_frame(rx: int, ry: int, *, is_64bit: bool = True) -> bytes:
    """构造多点触控 MOVE 帧字节序列。"""
    return pack_input_events(
        (
            (EV_ABS, ABS_MT_POSITION_X, rx),
            (EV_ABS, ABS_MT_POSITION_Y, ry),
            (EV_SYN, SYN_REPORT, 0),
        ),
        is_64bit=is_64bit,
    )


def build_up_frame(
    *,
    up_tracking_id: int = -1,
    is_64bit: bool = True,
) -> bytes:
    """构造多点触控 UP 帧字节序列。"""
    return pack_input_events(
        (
            (EV_ABS, ABS_MT_TRACKING_ID, up_tracking_id),
            (EV_KEY, BTN_TOUCH, 0),
            (EV_SYN, SYN_REPORT, 0),
        ),
        is_64bit=is_64bit,
    )


def detect_device_is_64bit(device: Any) -> bool:
    """通过 `uname -m` 检测模拟器内核是否为 64 位（决定 `input_event` 结构体布局）。"""
    try:
        arch = str(device.shell("uname -m") or "").strip().lower()
    except Exception as exc:
        logger.debug("检测模拟器内核架构失败，默认按 64 位处理: %s", exc)
        return True
    if not arch:
        return True
    if "64" in arch:
        return True
    if any(token in arch for token in ("i386", "i686", "x86", "arm", "mips")):
        return False
    return True


class ADBController:
    """基于 `adb shell input swipe` 的通用触控实现（同时作为 `EvdevController` 的降级兜底）。"""

    def __init__(
        self,
        device: adbutils.AdbDevice,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
        rng: Optional[random.Random] = None,
    ) -> None:
        self.device = device
        self._sleep = sleep_fn
        self._rng = rng if rng is not None else random.Random()

    def tap_sample(self, sample: ClickSample, *, post_delay: bool = True) -> Point:
        """直接按给定采样点与按压时长执行单次触控点击（不重新做 3-sigma 采样）。"""
        down_pt = sample.down_point
        up_pt = sample.up_point
        self.device.shell(
            f"input swipe {down_pt.x} {down_pt.y} {up_pt.x} {up_pt.y} {sample.press_duration_ms}"
        )
        if post_delay:
            self._sleep(self._rng.uniform(0.02, 0.05))
        return down_pt

    def click(self, x: Point, clickable_area: Size) -> Point:
        sample = sample_click(x, clickable_area, rng=self._rng)
        return self.tap_sample(sample, post_delay=True)

    def swipe(self, start: Point, end: Point, duration: float = 0.5) -> None:
        """模拟手指在屏幕上从 start 滑动到 end。"""
        sx = int(round(start.x + self._rng.gauss(0.0, 4.0)))
        sy = int(round(start.y + self._rng.gauss(0.0, 4.0)))
        ex = int(round(end.x + self._rng.gauss(0.0, 4.0)))
        ey = int(round(end.y + self._rng.gauss(0.0, 4.0)))
        dur_ms = max(80, int(round(duration * 1000.0 * self._rng.uniform(0.9, 1.12))))
        self.device.shell(f"input swipe {sx} {sy} {ex} {ey} {dur_ms}")
        self._sleep(self._rng.uniform(0.06, 0.14))


class EvdevController:
    """基于持久化 `/dev/input/event1` 二进制管道的低延迟拟人触控控制器。"""

    def __init__(
        self,
        device: adbutils.AdbDevice,
        *,
        config: Optional[EvdevConfig] = None,
        device_node: str = "/dev/input/event1",
        rotation: Rotation = 90,
        screen_size: tuple[int, int] = (1600, 900),
        device_size: tuple[int, int] = (900, 1600),
        up_tracking_id: int = -1,
        easing: EasingMode = "ease_in_out",
        is_64bit: Optional[bool] = None,
        auto_fallback: bool = True,
        fallback_controller: Optional[ADBController] = None,
        pipe_factory: Optional[Callable[[list[str]], Any]] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        time_fn: Callable[[], float] = time.monotonic,
        rng: Optional[random.Random] = None,
    ) -> None:
        cfg = config or EvdevConfig(
            device_node=device_node,
            rotation=rotation,
            screen_size=screen_size,
            device_size=device_size,
            up_tracking_id=up_tracking_id,
            easing=easing,
            is_64bit=is_64bit,
            auto_fallback=auto_fallback,
        )
        self.config: EvdevConfig = cfg
        self.device = device
        self.device_node = cfg.device_node
        self.mapper = TouchCoordinateMapper(
            screen_width=cfg.screen_size[0],
            screen_height=cfg.screen_size[1],
            device_width=cfg.device_size[0],
            device_height=cfg.device_size[1],
            rotation=cfg.rotation,
        )
        self.up_tracking_id = int(cfg.up_tracking_id)
        self.easing: EasingMode = cfg.easing
        self.auto_fallback = cfg.auto_fallback
        self._sleep = sleep_fn
        self._now = time_fn
        self._rng = rng if rng is not None else random.Random()
        self._pipe_factory = pipe_factory or self._default_pipe_factory
        self._fallback = fallback_controller or ADBController(
            device, sleep_fn=sleep_fn, rng=self._rng
        )
        self._is_64bit: bool = (
            detect_device_is_64bit(device) if cfg.is_64bit is None else bool(cfg.is_64bit)
        )
        self._proc: Any = None
        self._lock = threading.Lock()
        self._is_touch_down: bool = False
        self._tracking_id: int = max(1, int(cfg.tracking_id_min))

    @property
    def is_64bit(self) -> bool:
        return self._is_64bit

    @staticmethod
    def _default_pipe_factory(cmd: list[str]) -> subprocess.Popen[bytes]:
        kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.PIPE,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        return subprocess.Popen(cmd, **kwargs)

    def _build_shell_command(self) -> list[str]:
        adb_bin = ensure_adb_executable() or "adb"
        serial = str(getattr(self.device, "serial", "") or "").strip()
        cmd = [adb_bin]
        if serial:
            cmd.extend(["-s", serial])
        cmd.extend(["shell", f"cat > {self.device_node}"])
        return cmd

    def _ensure_channel(self) -> Any:
        if self._proc is not None and self._proc.poll() is None and self._proc.stdin is not None:
            return self._proc
        self._close_channel_unlocked()
        cmd = self._build_shell_command()
        proc = self._pipe_factory(cmd)
        if proc is None or proc.stdin is None or proc.poll() is not None:
            raise OSError(f"无法建立 evdev 写入通道: {' '.join(cmd)}")
        self._proc = proc
        return proc

    def _close_channel_unlocked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except Exception:
            pass
        try:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=0.5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def close(self) -> None:
        """关闭持久化通道；若当前仍处于按下状态则先补发 UP 防卡按。"""
        with self._lock:
            if self._is_touch_down:
                self._safe_send_up_unlocked()
            self._close_channel_unlocked()

    def __enter__(self) -> EvdevController:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def _write_frame_unlocked(self, payload: bytes, *, allow_reconnect: bool = True) -> None:
        last_exc: Optional[Exception] = None
        attempts = max(1, int(self.config.reconnect_attempts)) if allow_reconnect else 1
        for attempt in range(attempts):
            try:
                proc = self._ensure_channel()
                proc.stdin.write(payload)
                proc.stdin.flush()
                if proc.poll() is not None:
                    raise BrokenPipeError("evdev shell channel exited unexpectedly")
                return
            except Exception as exc:
                last_exc = exc
                self._close_channel_unlocked()
                if attempt + 1 < attempts:
                    logger.warning("evdev 触控通道断开，尝试自动重连: %s", exc)
        assert last_exc is not None
        raise last_exc

    def _safe_send_up_unlocked(self) -> None:
        """异常退出或释放时尽最大努力补发 UP 帧，防止屏幕卡按。"""
        if not self._is_touch_down:
            return
        up_frame = build_up_frame(
            up_tracking_id=self.up_tracking_id,
            is_64bit=self._is_64bit,
        )
        try:
            self._write_frame_unlocked(up_frame, allow_reconnect=True)
        except Exception as exc:
            logger.warning("补发 evdev UP 帧失败: %s", exc)
        finally:
            self._is_touch_down = False

    def _next_tracking_id(self) -> int:
        tid = self._tracking_id
        lo = max(1, int(self.config.tracking_id_min))
        hi = max(lo, int(self.config.tracking_id_max))
        self._tracking_id = lo if tid >= hi else tid + 1
        return tid

    def _sleep_until(self, target_time: float) -> None:
        remaining = target_time - self._now()
        if remaining > 0.0:
            self._sleep(remaining)

    def tap_sample(self, sample: ClickSample, *, post_delay: bool = True) -> Point:
        """直接按给定采样点与按压时长执行单次 evdev 触控点击（不重新做 3-sigma 采样）。"""
        down_rx, down_ry = self.mapper.map_point(sample.down_point)
        up_rx, up_ry = self.mapper.map_point(sample.up_point)

        with self._lock:
            try:
                down_frame = build_down_frame(
                    down_rx,
                    down_ry,
                    tracking_id=self._next_tracking_id(),
                    slot=self.config.mt_slot,
                    is_64bit=self._is_64bit,
                )
                self._write_frame_unlocked(down_frame, allow_reconnect=True)
                self._is_touch_down = True

                self._sleep(sample.press_duration_ms / 1000.0)

                if (up_rx, up_ry) != (down_rx, down_ry):
                    move_frame = build_move_frame(up_rx, up_ry, is_64bit=self._is_64bit)
                    self._write_frame_unlocked(move_frame, allow_reconnect=False)

                up_frame = build_up_frame(
                    up_tracking_id=self.up_tracking_id,
                    is_64bit=self._is_64bit,
                )
                self._write_frame_unlocked(up_frame, allow_reconnect=True)
                self._is_touch_down = False
            except Exception as exc:
                if self._is_touch_down:
                    self._safe_send_up_unlocked()
                if not self.auto_fallback or not isinstance(exc, OSError):
                    raise
                logger.warning("evdev 点击失败，自动降级为 ADB input swipe: %s", exc)
                return self._fallback.tap_sample(sample, post_delay=post_delay)

        if post_delay:
            self._sleep(self._rng.uniform(0.02, 0.05))
        return sample.down_point

    def click(self, x: Point, clickable_area: Size) -> Point:
        sample = sample_click(x, clickable_area, rng=self._rng)
        return self.tap_sample(sample, post_delay=True)

    def swipe(self, start: Point, end: Point, duration: float = 0.5) -> None:
        trajectory = sample_swipe(
            start,
            end,
            duration,
            easing=self.easing,
            screen_bounds=(self.mapper.screen_width, self.mapper.screen_height),
            rng=self._rng,
        )
        points = trajectory.points
        if not points:
            return

        with self._lock:
            try:
                first_rx, first_ry = self.mapper.map_point(Point(points[0].x, points[0].y))
                down_frame = build_down_frame(
                    first_rx,
                    first_ry,
                    tracking_id=self._next_tracking_id(),
                    slot=self.config.mt_slot,
                    is_64bit=self._is_64bit,
                )
                self._write_frame_unlocked(down_frame, allow_reconnect=True)
                self._is_touch_down = True

                t0 = self._now()
                for pt in points[1:]:
                    self._sleep_until(t0 + pt.timestamp_ms / 1000.0)
                    rx, ry = self.mapper.map_point(Point(pt.x, pt.y))
                    move_frame = build_move_frame(rx, ry, is_64bit=self._is_64bit)
                    self._write_frame_unlocked(move_frame, allow_reconnect=False)

                if trajectory.end_hold_ms > 0:
                    self._sleep(trajectory.end_hold_ms / 1000.0)

                up_frame = build_up_frame(
                    up_tracking_id=self.up_tracking_id,
                    is_64bit=self._is_64bit,
                )
                self._write_frame_unlocked(up_frame, allow_reconnect=True)
                self._is_touch_down = False
            except Exception as exc:
                if self._is_touch_down:
                    self._safe_send_up_unlocked()
                if not self.auto_fallback or not isinstance(exc, OSError):
                    raise
                logger.warning("evdev 滑动失败，自动降级为 ADB input swipe: %s", exc)
                self._fallback.swipe(start, end, duration=duration)
                return

        self._sleep(self._rng.uniform(0.05, 0.12))


def _parse_rotation_env(default: Rotation = 90) -> Rotation:
    raw = os.environ.get("ONMYOJI_TOUCH_ROTATION", "").strip()
    if raw in ("0", "90", "270"):
        return int(raw)  # type: ignore[return-value]
    return default


def create_controller(
    device: adbutils.AdbDevice,
    *,
    backend: Optional[Literal["evdev", "adb"]] = None,
    config: Optional[EvdevConfig] = None,
    rotation: Optional[Rotation] = None,
    device_node: str = "/dev/input/event1",
    up_tracking_id: int = -1,
    auto_fallback: bool = True,
) -> Controller:
    """工厂方法：默认创建带自动降级兜底的 `EvdevController`，支持环境变量切换。"""
    resolved_backend = (
        backend or os.environ.get("ONMYOJI_TOUCH_BACKEND", "evdev")
    ).strip().lower()
    if resolved_backend == "adb":
        return ADBController(device)

    if config is not None:
        return EvdevController(device, config=config)

    resolved_rotation: Rotation = (
        rotation if rotation is not None else _parse_rotation_env(90)
    )
    resolved_node = os.environ.get("ONMYOJI_TOUCH_NODE", device_node).strip() or device_node
    return EvdevController(
        device,
        config=EvdevConfig(
            device_node=resolved_node,
            rotation=resolved_rotation,
            up_tracking_id=up_tracking_id,
            auto_fallback=auto_fallback,
        ),
    )
