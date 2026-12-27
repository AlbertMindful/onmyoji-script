"""纯数学拟人触控轨迹生成器（不依赖 ADB，便于离线单元测试）。

提供：
1. `sample_click`：Session Bias 重心偏移 + 3-sigma 截断正态落点 + 截断正态按压时长 + 抬起 1~2px 微漂移。
2. `sample_swipe`：三阶贝塞尔弧线 + Ease-in-out / Ease-out 速度重参数化 +
   8~16ms 随机抖动采样间隔 + 中间点高斯抖动 + 终点抬起前短暂驻留。
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import random
from typing import Literal, Optional

from onmyoji.types.types import Point, Size

EasingMode = Literal["ease_in_out", "ease_out"]


@dataclass(frozen=True)
class ClickSample:
    """单次拟人点击采样结果。"""

    down_point: Point
    up_point: Point
    press_duration_ms: int


@dataclass(frozen=True)
class TouchPoint:
    """滑动轨迹上的单个采样点（含相对起点的目标时间戳，单位 ms）。"""

    x: int
    y: int
    timestamp_ms: float


@dataclass(frozen=True)
class SwipeTrajectory:
    """单次拟人滑动轨迹采样结果。"""

    points: tuple[TouchPoint, ...]
    end_hold_ms: int


def _clamp_int(val: int, low: int, high: int) -> int:
    if high < low:
        return low
    return max(low, min(high, val))


def _clamp_float(val: float, low: float, high: float) -> float:
    if high < low:
        return low
    return max(low, min(high, val))


def _truncated_gauss(
    mean: float,
    std: float,
    low: float,
    high: float,
    rng: random.Random,
    *,
    max_attempts: int = 16,
) -> float:
    """截断正态分布采样（拒绝采样为主，超次后做边界截断兜底）。"""
    if high <= low:
        return low
    if std <= 0.0:
        return _clamp_float(mean, low, high)
    for _ in range(max_attempts):
        val = rng.gauss(mean, std)
        if low <= val <= high:
            return val
    return _clamp_float(rng.gauss(mean, std), low, high)


def sample_click(
    center: Point,
    clickable_area: Size,
    *,
    session_bias: tuple[float, float] = (0.0, 0.0),
    press_mean_ms: float = 75.0,
    press_std_ms: float = 18.0,
    press_min_ms: int = 45,
    press_max_ms: int = 130,
    drift_range_px: tuple[float, float] = (1.0, 2.0),
    rng: Optional[random.Random] = None,
) -> ClickSample:
    """生成一次拟人点击：Session Bias 偏移 + 3-sigma 截断正态落点 + 按压时长 + 抬起微漂移。"""
    gen = rng if rng is not None else random.Random()

    width = max(0, int(clickable_area.width))
    height = max(0, int(clickable_area.height))
    half_w = width // 2
    half_h = height // 2

    min_x = int(center.x) - half_w
    max_x = int(center.x) + half_w
    min_y = int(center.y) - half_h
    max_y = int(center.y) + half_h

    bias_x_ratio = _clamp_float(float(session_bias[0]), -0.45, 0.45)
    bias_y_ratio = _clamp_float(float(session_bias[1]), -0.45, 0.45)

    if half_w > 0:
        sigma_x = max(1e-6, width / 6.0)
        mean_x = _clamp_float(float(center.x) + width * bias_x_ratio, float(min_x), float(max_x))
        down_x = int(round(_truncated_gauss(mean_x, sigma_x, float(min_x), float(max_x), gen)))
        down_x = _clamp_int(down_x, min_x, max_x)
    else:
        down_x = int(center.x)

    if half_h > 0:
        sigma_y = max(1e-6, height / 6.0)
        mean_y = _clamp_float(float(center.y) + height * bias_y_ratio, float(min_y), float(max_y))
        down_y = int(round(_truncated_gauss(mean_y, sigma_y, float(min_y), float(max_y), gen)))
        down_y = _clamp_int(down_y, min_y, max_y)
    else:
        down_y = int(center.y)

    press_ms = int(
        round(
            _truncated_gauss(
                press_mean_ms,
                press_std_ms,
                float(press_min_ms),
                float(press_max_ms),
                gen,
            )
        )
    )
    press_ms = _clamp_int(press_ms, press_min_ms, press_max_ms)

    drift_low = max(0.0, float(drift_range_px[0]))
    drift_high = max(drift_low, float(drift_range_px[1]))
    if drift_high > 0.0 and (half_w > 0 or half_h > 0):
        angle = gen.uniform(0.0, 2.0 * math.pi)
        radius = gen.uniform(drift_low, drift_high)
        up_x = _clamp_int(down_x + int(round(math.cos(angle) * radius)), min_x, max_x)
        up_y = _clamp_int(down_y + int(round(math.sin(angle) * radius)), min_y, max_y)
    else:
        up_x, up_y = down_x, down_y

    return ClickSample(
        down_point=Point(down_x, down_y),
        up_point=Point(up_x, up_y),
        press_duration_ms=press_ms,
    )


def _apply_easing(t: float, mode: EasingMode) -> float:
    t = _clamp_float(t, 0.0, 1.0)
    if mode == "ease_out":
        inv = 1.0 - t
        return 1.0 - inv * inv * inv
    # ease_in_out：余弦平滑曲线，起止导数为 0，轨迹自然呈现“两头密、中间疏”
    return 0.5 * (1.0 - math.cos(math.pi * t))


def _cubic_bezier(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    u: float,
) -> tuple[float, float]:
    inv = 1.0 - u
    b0 = inv * inv * inv
    b1 = 3.0 * inv * inv * u
    b2 = 3.0 * inv * u * u
    b3 = u * u * u
    x = b0 * p0[0] + b1 * p1[0] + b2 * p2[0] + b3 * p3[0]
    y = b0 * p0[1] + b1 * p1[1] + b2 * p2[1] + b3 * p3[1]
    return x, y


def sample_swipe(
    start: Point,
    end: Point,
    duration: float = 0.5,
    *,
    easing: EasingMode = "ease_in_out",
    step_ms_range: tuple[float, float] = (8.0, 16.0),
    arc_ratio_range: tuple[float, float] = (0.05, 0.15),
    jitter_sigma_px: float = 1.0,
    jitter_max_px: float = 2.0,
    end_hold_ms_range: tuple[int, int] = (20, 50),
    screen_bounds: Optional[tuple[int, int]] = None,
    rng: Optional[random.Random] = None,
) -> SwipeTrajectory:
    """生成三阶贝塞尔拟人滑动轨迹。"""
    gen = rng if rng is not None else random.Random()

    duration_ms = max(40.0, float(duration) * 1000.0)
    step_low = max(1.0, float(step_ms_range[0]))
    step_high = max(step_low, float(step_ms_range[1]))

    # 按 8~16ms 随机抖动间隔生成时间轴
    timestamps: list[float] = [0.0]
    cur = 0.0
    while True:
        nxt = cur + gen.uniform(step_low, step_high)
        if nxt >= duration_ms:
            break
        timestamps.append(nxt)
        cur = nxt
    if len(timestamps) >= 2 and (duration_ms - timestamps[-1]) < (step_low * 0.35):
        timestamps[-1] = duration_ms
    else:
        timestamps.append(duration_ms)

    # 三阶贝塞尔控制点：在起止点连线的法线方向做总距离 5%~15% 的随机偏移
    p0 = (float(start.x), float(start.y))
    p3 = (float(end.x), float(end.y))
    vx = p3[0] - p0[0]
    vy = p3[1] - p0[1]
    dist = math.hypot(vx, vy)

    if dist > 1e-6:
        nx = -vy / dist
        ny = vx / dist
        sign = -1.0 if gen.random() < 0.5 else 1.0
        arc_low = max(0.0, float(arc_ratio_range[0]))
        arc_high = max(arc_low, float(arc_ratio_range[1]))
        off1 = sign * dist * gen.uniform(arc_low, arc_high)
        off2 = sign * dist * gen.uniform(arc_low, arc_high)
        t1 = gen.uniform(0.24, 0.38)
        t2 = gen.uniform(0.62, 0.76)
        p1 = (p0[0] + vx * t1 + nx * off1, p0[1] + vy * t1 + ny * off1)
        p2 = (p0[0] + vx * t2 + nx * off2, p0[1] + vy * t2 + ny * off2)
    else:
        p1 = p0
        p2 = p3

    last_idx = len(timestamps) - 1
    points: list[TouchPoint] = []
    for idx, ts in enumerate(timestamps):
        t = ts / duration_ms if duration_ms > 0 else 1.0
        u = _apply_easing(t, easing)
        fx, fy = _cubic_bezier(p0, p1, p2, p3, u)

        # 中间采样点叠加 1~2px 高斯微抖动，起止点保持准确
        if 0 < idx < last_idx and jitter_sigma_px > 0.0 and jitter_max_px > 0.0:
            fx += _truncated_gauss(0.0, jitter_sigma_px, -jitter_max_px, jitter_max_px, gen)
            fy += _truncated_gauss(0.0, jitter_sigma_px, -jitter_max_px, jitter_max_px, gen)

        ix = int(round(fx))
        iy = int(round(fy))
        if screen_bounds is not None:
            ix = _clamp_int(ix, 0, max(0, int(screen_bounds[0]) - 1))
            iy = _clamp_int(iy, 0, max(0, int(screen_bounds[1]) - 1))

        points.append(TouchPoint(x=ix, y=iy, timestamp_ms=ts))

    hold_low = max(0, int(end_hold_ms_range[0]))
    hold_high = max(hold_low, int(end_hold_ms_range[1]))
    end_hold_ms = gen.randint(hold_low, hold_high)

    return SwipeTrajectory(points=tuple(points), end_hold_ms=end_hold_ms)
