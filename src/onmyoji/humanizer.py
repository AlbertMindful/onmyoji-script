"""无感拟人保护与节奏节律模块。

模拟真人的操作节律与作息习惯，全程自动在后台安全点执行，无需人工配置：
1. 疲劳节奏漂移：随连续运行时长平滑放慢常规操作间隔（叠加轻微高斯抖动），休整后恢复。
2. 短分神微停顿：每连续运行约 7~14 分钟随机停顿 5~16 秒（模拟看消息/喝水）。
3. 长休整周期：每连续运行约 25~42 分钟在安全界面自动休息 2.5~6 分钟，期间支持随时中断/暂停。
4. 任务切换缓冲：队列内多任务衔接时自动插入短暂自然停顿。
"""

from __future__ import annotations

from dataclasses import dataclass
import random
import time
from typing import Callable, Optional

from onmyoji.logger import get_logger

logger = get_logger(__name__)


def _format_brief_seconds(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    m, s = divmod(total, 60)
    if m > 0:
        return f"{m}分{s:02d}秒"
    return f"{s}秒"


@dataclass(frozen=True)
class HumanPacingConfig:
    """拟人保护节律参数（默认值面向日常长时间挂机，用户无感自动生效）。"""

    enabled: bool = True
    # 连续运行多少分钟后触发一次长休整
    work_block_minutes: tuple[float, float] = (35.0, 50.0)
    # 每次长休整持续秒数（1.5 ~ 3 分钟）
    long_break_seconds: tuple[float, float] = (90.0, 180.0)
    # 连续运行多少分钟后触发一次短分神停顿
    micro_break_interval_minutes: tuple[float, float] = (10.0, 18.0)
    # 每次短分神持续秒数
    micro_break_seconds: tuple[float, float] = (4.0, 12.0)
    # 疲劳最大放慢倍率（连续运行满一个工作块时平滑趋近该倍率，长休整后重置为 1.0）
    fatigue_max_scale: float = 1.15
    # 常规短间隔的高斯相对抖动幅度（±jitter）
    delay_jitter: float = 0.15
    # 多任务切换时的自然缓冲秒数（仅在已运行超过 min_elapsed_for_transition 秒时触发）
    task_transition_seconds: tuple[float, float] = (1.2, 3.0)
    min_elapsed_for_transition: float = 5.0


class HumanBehaviorGuard:
    """自动拟人节律保护器（无感运行，随时响应协作式停止与暂停）。"""

    def __init__(
        self,
        config: Optional[HumanPacingConfig] = None,
        *,
        time_fn: Callable[[], float] = time.monotonic,
        rng: Optional[random.Random] = None,
    ) -> None:
        self.config = config or HumanPacingConfig()
        self._now = time_fn
        self._rng = rng or random.Random()
        self._session_started_at: float = self._now()
        self._block_started_at: float = self._session_started_at
        self._next_micro_break_at: float = 0.0
        self._next_long_break_at: float = 0.0
        self.micro_breaks_taken: int = 0
        self.long_breaks_taken: int = 0
        self.total_rest_seconds: float = 0.0
        self.reset()

    def _sample_range(self, bounds: tuple[float, float]) -> float:
        low, high = bounds
        if high <= low:
            return max(0.0, low)
        mean = (low + high) / 2.0
        sigma = max((high - low) / 5.0, 1e-6)
        return max(low, min(high, self._rng.gauss(mean, sigma)))

    def reset(self) -> None:
        now = self._now()
        self._session_started_at = now
        self._block_started_at = now
        self._schedule_next_micro_break(now)
        self._schedule_next_long_break(now)

    def _schedule_next_micro_break(self, now: float) -> None:
        interval = self._sample_range(self.config.micro_break_interval_minutes) * 60.0
        self._next_micro_break_at = now + interval

    def _schedule_next_long_break(self, now: float) -> None:
        interval = self._sample_range(self.config.work_block_minutes) * 60.0
        self._next_long_break_at = now + interval

    @property
    def fatigue_scale(self) -> float:
        """当前疲劳倍率：随连续运行时长从 1.0 平滑升至 fatigue_max_scale，长休整后归位。"""
        if not self.config.enabled:
            return 1.0
        block_span = max(60.0, self._next_long_break_at - self._block_started_at)
        elapsed = max(0.0, self._now() - self._block_started_at)
        ratio = min(1.0, elapsed / block_span)
        return 1.0 + (max(1.0, self.config.fatigue_max_scale) - 1.0) * ratio

    def scale_delay(self, seconds: float) -> float:
        """对常规短间隔应用疲劳倍率与轻微自然抖动（不干扰 0 秒或超长显式等待）。"""
        if not self.config.enabled or seconds < 0.05 or seconds > 5.0:
            return seconds
        scale = self.fatigue_scale
        jitter = self.config.delay_jitter
        if jitter > 0:
            factor = max(1.0 - jitter, min(1.0 + jitter, self._rng.gauss(1.0, jitter / 2.5)))
            scale *= factor
        return max(0.05, seconds * scale)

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
        """在安全界面检查是否需要短分神或长休整；返回实际休整秒数。"""
        if not self.config.enabled or not is_safe_point:
            return 0.0

        now = self._now()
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
            self.long_breaks_taken += 1
            self.total_rest_seconds += duration
            self._block_started_at = after
            self._schedule_next_long_break(after)
            self._schedule_next_micro_break(after)
            logger.info("拟人保护：休整结束，恢复运行")
            return duration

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
        self.total_rest_seconds += duration
        return duration
