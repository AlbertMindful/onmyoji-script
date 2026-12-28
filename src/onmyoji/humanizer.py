"""宏观拟人行为节律、注意力状态机、作息控制与防卡死熔断模块。

提供：
1. `HumanizerConfig`（兼容别名 `HumanPacingConfig`）：集中管理状态机、多尺度休整、
   每日上限与作息黑名单（默认关闭）、Session Bias 重心漂移、视觉反应延迟、
   动态轮询退避、低频不完美习惯（默认开启）及同点连击熔断参数。
2. `AttentionState` 状态机：`FOCUSED` / `DISTRACTED` / `FATIGUED` 替代纯线性疲劳，
   结合对数正态分布与长尾走神停顿计算操作延迟。
3. 多尺度休整与作息控制：泊松/指数分布短停顿（5~20s）、中休整（40~90m -> 2~6m）、
   深度休整（2~4h -> 15~45m），以及可选的每日最大运行时长与作息黑名单。
4. `ClickCircuitBreaker`：15 次滑动窗口同点/同元素连击检测，防止异常卡死空点。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
import enum
import math
import random
import time
from typing import Any, Callable, Optional, Sequence, TypeVar

from onmyoji.logger import get_logger
from onmyoji.types.types import Point, Size

logger = get_logger(__name__)

_T = TypeVar("_T")


class AttentionState(enum.Enum):
    """拟人注意力状态机状态。"""

    FOCUSED = "focused"
    DISTRACTED = "distracted"
    FATIGUED = "fatigued"

    @property
    def label(self) -> str:
        if self is AttentionState.FOCUSED:
            return "专注"
        if self is AttentionState.DISTRACTED:
            return "摸鱼"
        return "倦怠"


class DailyLimitReachedError(Exception):
    """达到配置的每日最大累计运行时长后触发的安全停机信号。"""


class CircuitBreakerTrippedError(Exception):
    """连续同点/同元素点击触发熔断且恢复失败后抛出的安全中止信号。"""


def _format_brief_seconds(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}小时{m:02d}分{s:02d}秒"
    if m > 0:
        return f"{m}分{s:02d}秒"
    return f"{s}秒"


# 结算安全多区域点击池（严格避开战斗失败界面中部按钮 x=340..1260, y=500..750）
SETTLEMENT_CLICK_POOL: tuple[tuple[Point, Size], ...] = (
    (Point(180, 320), Size(height=140, width=160)),
    (Point(1420, 320), Size(height=140, width=160)),
    (Point(180, 780), Size(height=120, width=160)),
    (Point(1420, 780), Size(height=120, width=160)),
    (Point(800, 140), Size(height=90, width=420)),
)

# 结算安全区白名单（含各副本 _SETTLEMENT_ZONES，严格避开战败弹窗按钮区）
SETTLEMENT_SAFE_ZONES: tuple[tuple[Point, Size], ...] = SETTLEMENT_CLICK_POOL + (
    (Point(1440, 640), Size(height=140, width=110)),
    (Point(800, 845), Size(height=44, width=240)),
    (Point(165, 580), Size(height=140, width=110)),
)

# 启动过场动画跳过安全点击池（避开启动页四角小图标与底部「进入游戏」按钮）
INTRO_SKIP_CLICK_POOL: tuple[tuple[Point, Size], ...] = (
    (Point(800, 320), Size(height=120, width=280)),
    (Point(420, 450), Size(height=120, width=180)),
    (Point(1180, 450), Size(height=120, width=180)),
    (Point(800, 500), Size(height=100, width=240)),
)


def is_in_settlement_safe_zone(
    center: Point, clickable_area: Optional[Size] = None
) -> bool:
    """判断给定点击区域是否完全落在结算安全区白名单内。"""
    half_w = max(0, int(clickable_area.width) // 2) if clickable_area is not None else 0
    half_h = max(0, int(clickable_area.height) // 2) if clickable_area is not None else 0
    tx1, tx2 = center.x - half_w, center.x + half_w
    ty1, ty2 = center.y - half_h, center.y + half_h

    for z_center, z_size in SETTLEMENT_SAFE_ZONES:
        zw = max(0, int(z_size.width) // 2)
        zh = max(0, int(z_size.height) // 2)
        zx1, zx2 = z_center.x - zw, z_center.x + zw
        zy1, zy2 = z_center.y - zh, z_center.y + zh
        if zx1 <= tx1 and tx2 <= zx2 and zy1 <= ty1 and ty2 <= zy2:
            return True
    return False


@dataclass(frozen=True)
class RageClickTap:
    """不耐烦连点（Rage Click / Multi-Tap）序列中的单次补点动作。"""

    down_point: Point
    up_point: Point
    press_duration_ms: int
    delay_before_ms: int


@dataclass(frozen=True)
class RageClickPlan:
    """独立的结算不耐烦连点执行计划（首点 + 1~3 次小团簇补点）。"""

    anchor_point: Point
    first_press_duration_ms: int
    extra_taps: tuple[RageClickTap, ...]

    @property
    def total_taps(self) -> int:
        return 1 + len(self.extra_taps)


@dataclass(frozen=True)
class HumanizerConfig:
    """拟人保护节律、作息与熔断参数（所有阈值/概率集中管理）。"""

    enabled: bool = True

    # --- 注意力状态机 ---
    focused_duration_minutes: tuple[float, float] = (10.0, 25.0)
    focused_delay_scale: tuple[float, float] = (0.85, 1.05)
    focused_lognormal_sigma: float = 0.06
    focused_long_tail_prob: float = 0.02

    distracted_duration_minutes: tuple[float, float] = (15.0, 40.0)
    distracted_delay_scale: tuple[float, float] = (1.30, 2.20)
    distracted_lognormal_sigma: float = 0.22
    distracted_long_tail_prob: float = 0.11

    fatigued_duration_minutes: tuple[float, float] = (12.0, 30.0)
    fatigued_delay_scale: tuple[float, float] = (1.15, 1.60)
    fatigued_lognormal_sigma: float = 0.14
    fatigued_long_tail_prob: float = 0.05

    long_tail_pause_seconds: tuple[float, float] = (3.0, 8.0)
    fatigue_onset_hours: float = 2.0

    # --- 兼容字段：疲劳线性倍率与抖动幅度 ---
    fatigue_max_scale: float = 1.15
    delay_jitter: float = 0.15

    # --- 多尺度休整 ---
    # 短停顿（泊松/指数分布随机穿插 5~20s）
    micro_break_interval_minutes: tuple[float, float] = (10.0, 18.0)
    micro_break_seconds: tuple[float, float] = (5.0, 20.0)
    micro_break_use_exponential: bool = True
    # 中休整（每 40~90 分钟停 2~6 分钟）
    work_block_minutes: tuple[float, float] = (40.0, 90.0)
    long_break_seconds: tuple[float, float] = (120.0, 360.0)
    # 深度休整（每 2~4 小时停 15~45 分钟）
    deep_break_interval_minutes: tuple[float, float] = (120.0, 240.0)
    deep_break_seconds: tuple[float, float] = (900.0, 2700.0)
    # 多任务切换自然缓冲
    task_transition_seconds: tuple[float, float] = (1.2, 3.0)
    min_elapsed_for_transition: float = 5.0

    # --- 每日上限与作息黑名单（默认关闭，正式长时间挂机按需开启） ---
    daily_limit_enabled: bool = False
    daily_max_runtime_hours: tuple[float, float] = (8.0, 10.0)
    quiet_hours_enabled: bool = False
    quiet_hours_start: int = 2
    quiet_hours_end: int = 8

    # --- 点击重心漂移（Session Bias） ---
    session_bias_enabled: bool = True
    session_bias_range: tuple[float, float] = (-0.18, 0.18)
    session_bias_refresh_minutes: tuple[float, float] = (20.0, 40.0)

    # --- 视觉反应延迟与动态轮询退避 ---
    visual_reaction_enabled: bool = True
    visual_reaction_ms: tuple[int, int] = (250, 500)
    dynamic_polling_enabled: bool = True
    dynamic_polling_range: tuple[float, float] = (0.8, 1.5)

    # --- 低频不完美习惯（默认开启）与任务顺序微扰（默认关闭） ---
    imperfect_habits_enabled: bool = True
    safe_misclick_prob: float = 0.008
    settlement_extra_tap_prob: float = 0.065
    settlement_extra_tap_delay_ms: tuple[int, int] = (120, 260)
    daily_task_order_perturbation_enabled: bool = False

    # --- 结算不耐烦连点（Rage Click / Multi-Tap） ---
    rage_click_extra_tap_weights: tuple[tuple[int, float], ...] = (
        (1, 0.40),
        (2, 0.40),
        (3, 0.20),
    )
    rage_click_interval_ms: tuple[int, int] = (120, 250)
    rage_click_final_buffer_ms: tuple[int, int] = (30, 60)
    rage_click_press_ms: tuple[int, int] = (35, 65)
    rage_click_cluster_drift_px: tuple[float, float] = (2.0, 6.0)
    rage_click_fatigued_prob_scale: float = 0.40

    # --- 进游戏启动动画跳过（偶尔不耐烦连点） ---
    intro_skip_rage_click_prob: float = 0.28
    intro_skip_initial_delay_seconds: tuple[float, float] = (1.8, 3.2)
    intro_skip_retry_interval_seconds: tuple[float, float] = (2.2, 4.0)

    # --- 同点连击熔断保护 ---
    circuit_breaker_enabled: bool = True
    circuit_breaker_window_size: int = 15
    circuit_breaker_consecutive_threshold: int = 8
    circuit_breaker_radius_px: float = 36.0
    circuit_breaker_max_recoveries: int = 1


# 向后兼容旧配置名
HumanPacingConfig = HumanizerConfig


@dataclass(frozen=True)
class ClickRecord:
    """滑动窗口内的单次点击记录。"""

    target: Optional[str]
    x: int
    y: int
    timestamp: float


@dataclass(frozen=True)
class CircuitBreakerResult:
    """单次点击后的熔断判定结果。"""

    tripped: bool
    consecutive_count: int
    reason: str = ""


class ClickCircuitBreaker:
    """最近 N 次点击滑动窗口同点/同元素连击熔断器。"""

    def __init__(
        self,
        *,
        enabled: bool = True,
        window_size: int = 15,
        consecutive_threshold: int = 8,
        radius_px: float = 36.0,
        max_recoveries: int = 1,
    ) -> None:
        self.enabled: bool = enabled
        self.window_size: int = max(2, int(window_size))
        self.consecutive_threshold: int = max(2, int(consecutive_threshold))
        self.radius_px: float = max(1.0, float(radius_px))
        self.max_recoveries: int = max(0, int(max_recoveries))
        self._window: deque[ClickRecord] = deque(maxlen=self.window_size)
        self._streak: list[ClickRecord] = []
        self._recoveries_used: int = 0
        self._last_scene: Any = None

    @property
    def window(self) -> tuple[ClickRecord, ...]:
        return tuple(self._window)

    @property
    def recoveries_used(self) -> int:
        return self._recoveries_used

    @property
    def consecutive_count(self) -> int:
        return len(self._streak)

    def reset(self) -> None:
        self._window.clear()
        self._streak.clear()
        self._recoveries_used = 0
        self._last_scene = None

    def clear_streak(self) -> None:
        self._streak.clear()

    def notify_scene_changed(self, scene: Any) -> bool:
        """场景发生变化时自动重置连击计数与恢复计数。"""
        if scene is None:
            return False
        if self._last_scene is None:
            self._last_scene = scene
            return False
        if scene != self._last_scene:
            self._last_scene = scene
            self._streak.clear()
            self._recoveries_used = 0
            return True
        return False

    def _is_same_spot(self, prev: ClickRecord, cur: ClickRecord) -> bool:
        if prev.target and cur.target and prev.target == cur.target:
            return True
        return math.hypot(cur.x - prev.x, cur.y - prev.y) <= self.radius_px

    def record_click(
        self,
        *,
        target: Optional[str],
        x: int,
        y: int,
        timestamp: float,
    ) -> CircuitBreakerResult:
        rec = ClickRecord(target=target, x=int(x), y=int(y), timestamp=float(timestamp))
        self._window.append(rec)

        if not self.enabled:
            return CircuitBreakerResult(tripped=False, consecutive_count=0)

        if not self._streak:
            self._streak = [rec]
        elif self._is_same_spot(self._streak[-1], rec):
            self._streak.append(rec)
        else:
            self._streak = [rec]

        count = len(self._streak)
        if count >= self.consecutive_threshold:
            desc = f"元素 {target}" if target else f"坐标 ({x}, {y}) 附近"
            return CircuitBreakerResult(
                tripped=True,
                consecutive_count=count,
                reason=f"连续 {count} 次点击 {desc} 但场景未切换",
            )
        return CircuitBreakerResult(tripped=False, consecutive_count=count)

    def can_attempt_recovery(self) -> bool:
        return self._recoveries_used < self.max_recoveries

    def mark_recovery_attempted(self) -> None:
        self._recoveries_used += 1
        self._streak.clear()


def pick_settlement_click_zone(
    rng: Optional[random.Random] = None,
) -> tuple[Point, Size]:
    """从结算多区域安全点击池随机选取一个落点区域。"""
    gen = rng if rng is not None else random.Random()
    return gen.choice(SETTLEMENT_CLICK_POOL)


def pick_intro_skip_click_zone(
    rng: Optional[random.Random] = None,
) -> tuple[Point, Size]:
    """从启动动画跳过安全点击池随机选取一个落点区域。"""
    gen = rng if rng is not None else random.Random()
    return gen.choice(INTRO_SKIP_CLICK_POOL)


def perturb_independent_tasks(
    tasks: Sequence[_T],
    *,
    enabled: bool = False,
    rng: Optional[random.Random] = None,
) -> list[_T]:
    """对独立日常任务列表做轻量相邻交换扰动（默认关闭，仅在配置开启时生效）。"""
    result = list(tasks)
    if not enabled or len(result) < 2:
        return result
    gen = rng if rng is not None else random.Random()
    for idx in range(len(result) - 1):
        if gen.random() < 0.35:
            result[idx], result[idx + 1] = result[idx + 1], result[idx]
    return result


class HumanBehaviorGuard:
    """宏观拟人节律保护器（注意力状态机 + 多尺度休整 + Session Bias + 熔断保护）。"""

    def __init__(
        self,
        config: Optional[HumanizerConfig] = None,
        *,
        time_fn: Callable[[], float] = time.monotonic,
        wall_clock_fn: Optional[Callable[[], datetime]] = None,
        rng: Optional[random.Random] = None,
        extra_fatigue_weight_fn: Optional[Callable[[], float]] = None,
    ) -> None:
        self.config: HumanizerConfig = config or HumanizerConfig()
        self._now = time_fn
        self._wall_now = wall_clock_fn or datetime.now
        self._rng = rng or random.Random()
        self._extra_fatigue_weight_fn: Optional[Callable[[], float]] = (
            extra_fatigue_weight_fn
        )

        self._session_started_at: float = 0.0
        self._block_started_at: float = 0.0
        self._next_micro_break_at: float = 0.0
        self._next_long_break_at: float = 0.0
        self._next_deep_break_at: float = 0.0

        self._attention_state: AttentionState = AttentionState.FOCUSED
        self._state_expires_at: float = 0.0
        self._session_bias: tuple[float, float] = (0.0, 0.0)
        self._next_bias_refresh_at: float = 0.0
        self._daily_limit_seconds: float = 0.0
        self._active_runtime_seconds: float = 0.0
        self._last_active_mark: float = 0.0
        self._last_seen_scene: Any = None
        self._dynamic_poll_ticks: int = 0

        self.micro_breaks_taken: int = 0
        self.long_breaks_taken: int = 0
        self.deep_breaks_taken: int = 0
        self.total_rest_seconds: float = 0.0
        self.circuit_breaker: ClickCircuitBreaker = ClickCircuitBreaker(
            enabled=self.config.circuit_breaker_enabled,
            window_size=self.config.circuit_breaker_window_size,
            consecutive_threshold=self.config.circuit_breaker_consecutive_threshold,
            radius_px=self.config.circuit_breaker_radius_px,
            max_recoveries=self.config.circuit_breaker_max_recoveries,
        )
        self.reset()

    def _sample_range(self, bounds: tuple[float, float]) -> float:
        low, high = bounds
        if high <= low:
            return max(0.0, low)
        mean = (low + high) / 2.0
        sigma = max((high - low) / 5.0, 1e-6)
        return max(low, min(high, self._rng.gauss(mean, sigma)))

    def _sample_exponential_clamped(self, bounds: tuple[float, float]) -> float:
        low, high = bounds
        if high <= low:
            return max(0.0, low)
        mean = (low + high) / 2.0
        val = self._rng.expovariate(1.0 / max(mean, 1e-6))
        return max(low, min(high, val))

    def reset(self) -> None:
        now = self._now()
        self._session_started_at = now
        self._block_started_at = now
        self._last_active_mark = now
        self._active_runtime_seconds = 0.0
        self._last_seen_scene = None
        self._dynamic_poll_ticks = 0
        self._daily_limit_seconds = (
            self._sample_range(self.config.daily_max_runtime_hours) * 3600.0
        )
        self._set_attention_state(AttentionState.FOCUSED, now)
        self._refresh_session_bias(now)
        self._schedule_next_micro_break(now)
        self._schedule_next_long_break(now)
        self._schedule_next_deep_break(now)
        self.circuit_breaker.reset()

    def _account_active_time(self, now: float) -> None:
        delta = max(0.0, now - self._last_active_mark)
        self._active_runtime_seconds += delta
        self._last_active_mark = now

    def _set_attention_state(self, state: AttentionState, now: float) -> None:
        self._attention_state = state
        if state is AttentionState.FOCUSED:
            dur_min = self._sample_range(self.config.focused_duration_minutes)
        elif state is AttentionState.DISTRACTED:
            dur_min = self._sample_range(self.config.distracted_duration_minutes)
        else:
            dur_min = self._sample_range(self.config.fatigued_duration_minutes)
        self._state_expires_at = now + max(60.0, dur_min * 60.0)

    def set_extra_fatigue_weight_fn(
        self, fn: Optional[Callable[[], float]]
    ) -> None:
        """设置外部倦怠权重增益回调（供托管调度器在高强档后期拉高倦怠权重）。"""
        self._extra_fatigue_weight_fn = fn

    def reset_after_offline(self) -> None:
        """长时间离线或夜间休眠醒来后，恢复专注态并重新安排段内休整。"""
        now = self._now()
        self._last_active_mark = now
        self._block_started_at = now
        self._set_attention_state(AttentionState.FOCUSED, now)
        self._refresh_session_bias(now)
        self._schedule_next_micro_break(now)
        self._schedule_next_long_break(now)
        self._schedule_next_deep_break(now)
        self.circuit_breaker.clear_streak()

    def _maybe_transition_attention_state(self, now: float) -> AttentionState:
        if now < self._state_expires_at:
            return self._attention_state

        uptime_hours = max(0.0, self._active_runtime_seconds / 3600.0)
        onset = max(0.25, float(self.config.fatigue_onset_hours))
        extra_fatigue = 0.0
        if self._extra_fatigue_weight_fn is not None:
            try:
                extra_fatigue = max(0.0, float(self._extra_fatigue_weight_fn()))
            except Exception:
                extra_fatigue = 0.0
        fatigue_weight = min(0.85, 0.08 + 0.35 * (uptime_hours / onset) + extra_fatigue)

        if self._attention_state is AttentionState.FOCUSED:
            candidates = (AttentionState.DISTRACTED, AttentionState.FATIGUED, AttentionState.FOCUSED)
            weights = (max(0.15, 0.72 - fatigue_weight * 0.6), fatigue_weight, 0.15)
        elif self._attention_state is AttentionState.DISTRACTED:
            candidates = (AttentionState.FOCUSED, AttentionState.FATIGUED, AttentionState.DISTRACTED)
            weights = (max(0.15, 0.65 - fatigue_weight * 0.5), fatigue_weight, 0.20)
        else:
            candidates = (AttentionState.DISTRACTED, AttentionState.FOCUSED, AttentionState.FATIGUED)
            weights = (0.45, 0.25, max(0.20, fatigue_weight))

        next_state = self._rng.choices(candidates, weights=weights, k=1)[0]
        prev_state = self._attention_state
        self._set_attention_state(next_state, now)
        if next_state is not prev_state:
            logger.info(
                "拟人节律：注意力状态切换 [%s -> %s]",
                prev_state.label,
                next_state.label,
            )
        return next_state

    @property
    def attention_state(self) -> AttentionState:
        now = self._now()
        self._account_active_time(now)
        return self._maybe_transition_attention_state(now)

    @property
    def state_label(self) -> str:
        return self.attention_state.label

    def _refresh_session_bias(self, now: float) -> None:
        if not self.config.session_bias_enabled:
            self._session_bias = (0.0, 0.0)
        else:
            lo, hi = self.config.session_bias_range
            self._session_bias = (
                self._rng.uniform(lo, hi),
                self._rng.uniform(lo, hi),
            )
        interval = self._sample_range(self.config.session_bias_refresh_minutes) * 60.0
        self._next_bias_refresh_at = now + max(60.0, interval)

    @property
    def session_bias(self) -> tuple[float, float]:
        """当前阶段的点击重心偏移 `(bias_x_ratio, bias_y_ratio)`，定期自动刷新。"""
        if not self.config.enabled or not self.config.session_bias_enabled:
            return (0.0, 0.0)
        now = self._now()
        if now >= self._next_bias_refresh_at:
            self._refresh_session_bias(now)
        return self._session_bias

    def apply_session_bias(self, center: Point, clickable_area: Size) -> Point:
        """在代理层将 Session Bias 叠加到目标中心点并严格做边界 Clamp。"""
        bx, by = self.session_bias
        if bx == 0.0 and by == 0.0:
            return center
        width = max(0, int(clickable_area.width))
        height = max(0, int(clickable_area.height))
        half_w = width // 2
        half_h = height // 2
        shifted_x = int(round(center.x + width * bx))
        shifted_y = int(round(center.y + height * by))
        clamped_x = max(center.x - half_w, min(center.x + half_w, shifted_x))
        clamped_y = max(center.y - half_h, min(center.y + half_h, shifted_y))
        return Point(clamped_x, clamped_y)

    def _schedule_next_micro_break(self, now: float) -> None:
        if self.config.micro_break_use_exponential:
            interval_min = self._sample_exponential_clamped(
                self.config.micro_break_interval_minutes
            )
        else:
            interval_min = self._sample_range(self.config.micro_break_interval_minutes)
        self._next_micro_break_at = now + interval_min * 60.0

    def _schedule_next_long_break(self, now: float) -> None:
        interval = self._sample_range(self.config.work_block_minutes) * 60.0
        self._next_long_break_at = now + interval

    def _schedule_next_deep_break(self, now: float) -> None:
        interval = self._sample_range(self.config.deep_break_interval_minutes) * 60.0
        self._next_deep_break_at = now + interval

    @property
    def fatigue_scale(self) -> float:
        """当前连续工作块内的疲劳倍率（休整后归位为 1.0）。"""
        if not self.config.enabled:
            return 1.0
        block_span = max(60.0, self._next_long_break_at - self._block_started_at)
        elapsed = max(0.0, self._now() - self._block_started_at)
        ratio = min(1.0, elapsed / block_span)
        return 1.0 + (max(1.0, self.config.fatigue_max_scale) - 1.0) * ratio

    def _state_delay_params(
        self, state: AttentionState
    ) -> tuple[tuple[float, float], float, float]:
        if state is AttentionState.FOCUSED:
            return (
                self.config.focused_delay_scale,
                self.config.focused_lognormal_sigma,
                self.config.focused_long_tail_prob,
            )
        if state is AttentionState.DISTRACTED:
            return (
                self.config.distracted_delay_scale,
                self.config.distracted_lognormal_sigma,
                self.config.distracted_long_tail_prob,
            )
        return (
            self.config.fatigued_delay_scale,
            self.config.fatigued_lognormal_sigma,
            self.config.fatigued_long_tail_prob,
        )

    def scale_delay(self, seconds: float) -> float:
        """结合注意力状态机与对数正态分布缩放常规操作间隔（保留对外签名）。"""
        if not self.config.enabled or seconds < 0.05 or seconds > 5.0:
            return seconds

        # delay_jitter == 0.0 时保持确定性行为，便于单测验证
        if self.config.delay_jitter <= 0.0:
            return max(0.05, seconds * self.fatigue_scale)

        state = self.attention_state
        (low_scale, high_scale), sigma, tail_prob = self._state_delay_params(state)
        base_scale = (low_scale + high_scale) / 2.0
        lognormal_factor = self._rng.lognormvariate(math.log(max(0.1, base_scale)), max(0.01, sigma))
        scale = max(low_scale, min(high_scale, lognormal_factor))
        scaled = max(0.05, seconds * scale)

        if tail_prob > 0.0 and self._rng.random() < tail_prob:
            tail_pause = self._sample_range(self.config.long_tail_pause_seconds)
            scaled += tail_pause

        return scaled

    def consume_visual_reaction_delay(self, scene: Any) -> float:
        """场景首次出现时返回 250~500ms 视觉反应延迟，持续停留在同一界面返回 0。"""
        if not self.config.enabled or not self.config.visual_reaction_enabled:
            self._last_seen_scene = scene
            return 0.0
        if scene is None or scene == self._last_seen_scene:
            return 0.0
        self._last_seen_scene = scene
        self._dynamic_poll_ticks = 0
        low_ms, high_ms = self.config.visual_reaction_ms
        if high_ms <= low_ms:
            return max(0.0, low_ms / 1000.0)
        return self._rng.uniform(low_ms, high_ms) / 1000.0

    def next_poll_interval(
        self,
        base_seconds: float,
        *,
        is_waiting_scene: bool = False,
    ) -> float:
        """战斗/加载等待期的动态轮询退避（0.8s ~ 1.5s）。"""
        if (
            not self.config.enabled
            or not self.config.dynamic_polling_enabled
            or not is_waiting_scene
        ):
            self._dynamic_poll_ticks = 0
            return base_seconds
        self._dynamic_poll_ticks += 1
        low, high = self.config.dynamic_polling_range
        progress = min(1.0, self._dynamic_poll_ticks / 8.0)
        target = low + (high - low) * progress
        jitter = self._rng.uniform(-0.08, 0.08)
        return max(low, min(high, target + jitter))

    def should_trigger_safe_misclick(self) -> bool:
        """低频安全误触开关（随 imperfect_habits_enabled 默认开启）。"""
        if not self.config.enabled or not self.config.imperfect_habits_enabled:
            return False
        return self._rng.random() < max(0.0, self.config.safe_misclick_prob)

    def rage_click_probability(self) -> float:
        """按当前注意力状态计算结算不耐烦连点的有效触发概率。

        - `FOCUSED`：按 `settlement_extra_tap_prob` 正常触发；
        - `FATIGUED`：按 `rage_click_fatigued_prob_scale` 降低触发概率；
        - `DISTRACTED`（摸鱼态）：强制为 `0.0`。
        """
        if not self.config.enabled or not self.config.imperfect_habits_enabled:
            return 0.0
        base_prob = max(0.0, float(self.config.settlement_extra_tap_prob))
        if base_prob <= 0.0:
            return 0.0
        state = self.attention_state
        if state is AttentionState.DISTRACTED:
            return 0.0
        if state is AttentionState.FATIGUED:
            scale = max(0.0, min(1.0, float(self.config.rage_click_fatigued_prob_scale)))
            return base_prob * scale
        return base_prob

    def should_trigger_settlement_rage_click(
        self,
        safe_center: Point,
        safe_area: Optional[Size] = None,
    ) -> bool:
        """校验结算安全区白名单与注意力状态概率，判断是否触发不耐烦连点。"""
        if not is_in_settlement_safe_zone(safe_center, safe_area):
            return False
        prob = self.rage_click_probability()
        if prob <= 0.0:
            return False
        return self._rng.random() < prob

    def intro_skip_rage_click_probability(self) -> float:
        """按当前注意力状态计算跳过启动动画时触发不耐烦连点的概率。"""
        if not self.config.enabled or not self.config.imperfect_habits_enabled:
            return 0.0
        base_prob = max(0.0, float(self.config.intro_skip_rage_click_prob))
        if base_prob <= 0.0:
            return 0.0
        state = self.attention_state
        if state is AttentionState.DISTRACTED:
            return 0.0
        if state is AttentionState.FATIGUED:
            scale = max(0.0, min(1.0, float(self.config.rage_click_fatigued_prob_scale)))
            return base_prob * scale
        return base_prob

    def should_trigger_intro_skip_rage_click(self) -> bool:
        """判断本次跳过启动动画点击是否触发不耐烦连点（2~4 次小团簇补点）。"""
        prob = self.intro_skip_rage_click_probability()
        if prob <= 0.0:
            return False
        return self._rng.random() < prob

    def sample_intro_skip_initial_delay(self) -> float:
        """采样拉起游戏后首次点击跳过动画前的等待秒数。"""
        if not self.config.enabled:
            return 1.5
        return self._sample_range(self.config.intro_skip_initial_delay_seconds)

    def sample_intro_skip_retry_interval(self) -> float:
        """采样两次跳过动画尝试之间的自然等待秒数。"""
        if not self.config.enabled:
            return 2.0
        return self._sample_range(self.config.intro_skip_retry_interval_seconds)

    def sample_rage_click_extra_count(self) -> int:
        """按配置权重随机抽取额外补点次数（默认 +1:40%, +2:40%, +3:20%）。"""
        pairs = [
            (max(1, int(cnt)), max(0.0, float(weight)))
            for cnt, weight in self.config.rage_click_extra_tap_weights
            if weight > 0.0
        ]
        if not pairs:
            return 1
        counts = [p[0] for p in pairs]
        weights = [p[1] for p in pairs]
        return int(self._rng.choices(counts, weights=weights, k=1)[0])

    def _sample_rage_click_press_ms(self) -> int:
        lo, hi = self.config.rage_click_press_ms
        lo_i = max(1, int(min(lo, hi)))
        hi_i = max(lo_i, int(max(lo, hi)))
        return self._rng.randint(lo_i, hi_i)

    def _sample_cluster_point(
        self,
        anchor: Point,
        *,
        x_min: int,
        x_max: int,
        y_min: int,
        y_max: int,
    ) -> Point:
        """以首次实际落点为圆心叠加 2~6px 微小随机偏移，并严格 Clamp 在安全区内。"""
        d_lo, d_hi = self.config.rage_click_cluster_drift_px
        lo = max(0.0, float(min(d_lo, d_hi)))
        hi = max(lo, float(max(d_lo, d_hi)))

        dx, dy = 0, 0
        for _ in range(16):
            radius = self._rng.uniform(lo, hi)
            angle = self._rng.uniform(0.0, 2.0 * math.pi)
            cand_dx = int(round(radius * math.cos(angle)))
            cand_dy = int(round(radius * math.sin(angle)))
            dist = math.hypot(cand_dx, cand_dy)
            if lo <= dist <= hi:
                dx, dy = cand_dx, cand_dy
                break
        else:
            step = max(1, int(round(lo)))
            dx, dy = self._rng.choice(((step, 0), (-step, 0), (0, step), (0, -step)))

        px = max(x_min, min(x_max, anchor.x + dx))
        py = max(y_min, min(y_max, anchor.y + dy))
        return Point(px, py)

    def build_rage_click_plan(
        self,
        anchor_point: Point,
        safe_center: Point,
        safe_area: Size,
        *,
        extra_count: Optional[int] = None,
    ) -> RageClickPlan:
        """构造独立的结算不耐烦连点计划（不走 scale_delay 与视觉反应延迟）。

        - 额外补点次数按配置权重随机 `1~3` 次（总计 `2~4` 连点）；
        - 间隔开环随机 `120~250ms` 且呈前快后慢分布，最后一次补点额外增加 `30~60ms` 收势缓冲；
        - 按压时长覆盖为 `35~65ms`；
        - 补点落点以 `anchor_point` 为圆心偏移 `2~6px` 并严格 Clamp 在安全点击区域内。
        """
        count = (
            max(1, int(extra_count))
            if extra_count is not None
            else self.sample_rage_click_extra_count()
        )
        half_w = max(0, int(safe_area.width) // 2)
        half_h = max(0, int(safe_area.height) // 2)
        x_min, x_max = safe_center.x - half_w, safe_center.x + half_w
        y_min, y_max = safe_center.y - half_h, safe_center.y + half_h
        clamped_anchor = Point(
            max(x_min, min(x_max, anchor_point.x)),
            max(y_min, min(y_max, anchor_point.y)),
        )

        iv_lo, iv_hi = self.config.rage_click_interval_ms
        iv_lo_i = max(1, int(min(iv_lo, iv_hi)))
        iv_hi_i = max(iv_lo_i, int(max(iv_lo, iv_hi)))
        base_intervals = sorted(
            self._rng.randint(iv_lo_i, iv_hi_i) for _ in range(count)
        )

        buf_lo, buf_hi = self.config.rage_click_final_buffer_ms
        buf_lo_i = max(0, int(min(buf_lo, buf_hi)))
        buf_hi_i = max(buf_lo_i, int(max(buf_lo, buf_hi)))
        base_intervals[-1] += self._rng.randint(buf_lo_i, buf_hi_i)

        extra_taps: list[RageClickTap] = []
        for delay_ms in base_intervals:
            down_pt = self._sample_cluster_point(
                clamped_anchor,
                x_min=x_min,
                x_max=x_max,
                y_min=y_min,
                y_max=y_max,
            )
            up_x = max(x_min, min(x_max, down_pt.x + self._rng.randint(-1, 1)))
            up_y = max(y_min, min(y_max, down_pt.y + self._rng.randint(-1, 1)))
            extra_taps.append(
                RageClickTap(
                    down_point=down_pt,
                    up_point=Point(up_x, up_y),
                    press_duration_ms=self._sample_rage_click_press_ms(),
                    delay_before_ms=delay_ms,
                )
            )

        return RageClickPlan(
            anchor_point=clamped_anchor,
            first_press_duration_ms=self._sample_rage_click_press_ms(),
            extra_taps=tuple(extra_taps),
        )

    def plan_settlement_rage_click(
        self,
        anchor_point: Point,
        safe_center: Point,
        safe_area: Size,
    ) -> Optional[RageClickPlan]:
        """在满足白名单与注意力状态概率时返回完整的不耐烦连点计划，否则返回 None。"""
        if not self.should_trigger_settlement_rage_click(safe_center, safe_area):
            return None
        return self.build_rage_click_plan(anchor_point, safe_center, safe_area)

    def maybe_settlement_extra_tap_delay(self) -> Optional[float]:
        """兼容旧接口：按当前状态概率返回单次开环额外点击延迟。"""
        prob = self.rage_click_probability()
        if prob <= 0.0 or self._rng.random() >= prob:
            return None
        lo, hi = self.config.rage_click_interval_ms
        return self._rng.uniform(lo, hi) / 1000.0

    def is_in_quiet_hours(self, dt: Optional[datetime] = None) -> bool:
        if not self.config.quiet_hours_enabled:
            return False
        now_dt = dt or self._wall_now()
        start_h = int(self.config.quiet_hours_start) % 24
        end_h = int(self.config.quiet_hours_end) % 24
        hour = now_dt.hour
        if start_h == end_h:
            return False
        if start_h < end_h:
            return start_h <= hour < end_h
        return hour >= start_h or hour < end_h

    def seconds_until_quiet_hours_end(self, dt: Optional[datetime] = None) -> float:
        now_dt = dt or self._wall_now()
        if not self.is_in_quiet_hours(now_dt):
            return 0.0
        end_h = int(self.config.quiet_hours_end) % 24
        target = now_dt.replace(hour=end_h, minute=0, second=0, microsecond=0)
        if target <= now_dt:
            target = target + timedelta(days=1)
        return max(0.0, (target - now_dt).total_seconds())

    def check_daily_limit(self) -> bool:
        """检查是否已超过每日最大累计运行时长（仅在开启时生效）。"""
        if not self.config.enabled or not self.config.daily_limit_enabled:
            return False
        self._account_active_time(self._now())
        return self._active_runtime_seconds >= self._daily_limit_seconds

    def _rest_with_countdown(
        self,
        duration: float,
        sleep_fn: Callable[[float], None],
        *,
        label: str,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> float:
        remaining = max(0.0, duration)
        while remaining > 0:
            if on_status is not None:
                on_status(f"{label}（剩余 {_format_brief_seconds(remaining)}）")
            step = min(1.0, remaining)
            sleep_fn(step)
            remaining -= step
        return max(0.0, duration)

    def maybe_take_break(
        self,
        sleep_fn: Callable[[float], None],
        *,
        on_status: Optional[Callable[[str], None]] = None,
        is_safe_point: bool = True,
    ) -> float:
        """在安全界面检查作息黑名单、每日上限与短/中/深三档休整；返回实际休整秒数。"""
        if not self.config.enabled or not is_safe_point:
            return 0.0

        now = self._now()
        self._account_active_time(now)

        # 1. 每日累计运行时长上限（默认关闭）
        if self.config.daily_limit_enabled and self._active_runtime_seconds >= self._daily_limit_seconds:
            hours = self._active_runtime_seconds / 3600.0
            msg = f"已达每日运行时长上限（{hours:.1f} 小时），安全结束任务"
            logger.warning("拟人保护：%s", msg)
            if on_status is not None:
                on_status(msg)
            raise DailyLimitReachedError(msg)

        # 2. 作息黑名单休眠（默认关闭）
        if self.config.quiet_hours_enabled and self.is_in_quiet_hours():
            wait_sec = self.seconds_until_quiet_hours_end()
            if wait_sec > 0:
                logger.info(
                    "拟人保护：当前处于作息休眠时段（%02d:00~%02d:00），休眠 %s 后继续",
                    self.config.quiet_hours_start,
                    self.config.quiet_hours_end,
                    _format_brief_seconds(wait_sec),
                )
                self._rest_with_countdown(
                    wait_sec,
                    sleep_fn,
                    label="作息休眠中",
                    on_status=on_status,
                )
                after = self._now()
                self._last_active_mark = after
                self.total_rest_seconds += wait_sec
                self._block_started_at = after
                self._set_attention_state(AttentionState.FOCUSED, after)
                self._refresh_session_bias(after)
                self._schedule_next_micro_break(after)
                self._schedule_next_long_break(after)
                self._schedule_next_deep_break(after)
                return wait_sec

        # 3. 深度休整（每 2~4 小时停 15~45 分钟）
        if now >= self._next_deep_break_at:
            worked_min = (now - self._session_started_at) / 60.0
            duration = self._sample_range(self.config.deep_break_seconds)
            logger.info(
                "拟人保护：已累计运行 %.1f 分钟，进入深度休整 %s",
                worked_min,
                _format_brief_seconds(duration),
            )
            self._rest_with_countdown(
                duration,
                sleep_fn,
                label="拟人深度休整中",
                on_status=on_status,
            )
            after = self._now()
            self._last_active_mark = after
            self.deep_breaks_taken += 1
            self.total_rest_seconds += duration
            self._block_started_at = after
            self._set_attention_state(AttentionState.FOCUSED, after)
            self._refresh_session_bias(after)
            self._schedule_next_deep_break(after)
            self._schedule_next_long_break(after)
            self._schedule_next_micro_break(after)
            logger.info("拟人保护：深度休整结束，恢复专注运行")
            return duration

        # 4. 中休整（每 40~90 分钟停 2~6 分钟）
        if now >= self._next_long_break_at:
            worked_min = (now - self._block_started_at) / 60.0
            duration = self._sample_range(self.config.long_break_seconds)
            logger.info(
                "拟人保护：已连续运行 %.1f 分钟，自动休整 %s 后继续",
                worked_min,
                _format_brief_seconds(duration),
            )
            self._rest_with_countdown(
                duration,
                sleep_fn,
                label="拟人休整中",
                on_status=on_status,
            )
            after = self._now()
            self._last_active_mark = after
            self.long_breaks_taken += 1
            self.total_rest_seconds += duration
            self._block_started_at = after
            self._set_attention_state(AttentionState.FOCUSED, after)
            self._refresh_session_bias(after)
            self._schedule_next_long_break(after)
            self._schedule_next_micro_break(after)
            logger.info("拟人保护：休整结束，恢复运行")
            return duration

        # 5. 短停顿（泊松/指数分布 5~20 秒）
        if now >= self._next_micro_break_at:
            duration = self._sample_range(self.config.micro_break_seconds)
            logger.info(
                "拟人保护：自然短停顿 %s",
                _format_brief_seconds(duration),
            )
            self._rest_with_countdown(
                duration,
                sleep_fn,
                label="拟人短停顿",
                on_status=on_status,
            )
            after = self._now()
            self._last_active_mark = after
            self.micro_breaks_taken += 1
            self.total_rest_seconds += duration
            self._schedule_next_micro_break(after)
            return duration

        return 0.0

    def task_transition_pause(
        self,
        sleep_fn: Callable[[float], None],
        *,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> float:
        """多任务切换时插入自然过渡停顿（仅在会话已真实运行一段时间后触发）。"""
        if not self.config.enabled:
            return 0.0
        if (self._now() - self._session_started_at) < self.config.min_elapsed_for_transition:
            return 0.0
        duration = self._sample_range(self.config.task_transition_seconds)
        if duration <= 0:
            return 0.0
        self._rest_with_countdown(
            duration,
            sleep_fn,
            label="任务切换缓冲",
            on_status=on_status,
        )
        self._last_active_mark = self._now()
        self.total_rest_seconds += duration
        return duration
