"""Exploration configuration, stats, battle timing cache, and shared constants."""

from __future__ import annotations

from dataclasses import dataclass, field
import enum
import json
from pathlib import Path
import random
import re
import time
from typing import Callable, Iterable, Literal, Optional

import cv2
import numpy as np

from onmyoji.bot import Bot
from onmyoji.exceptions import TemplateNotExistedError
from onmyoji.logger import get_logger
from onmyoji.mapping import TEMPLATES
from onmyoji.ocr_engine import ocr
from onmyoji.tasks.battle_preset import apply_battle_preset, raise_if_preset_not_found
from onmyoji.tasks.bonus import BonusType
from onmyoji.types.scene import Scene, SceneElement
from onmyoji.types.template import Template
from onmyoji.types.types import Point, Size

logger = get_logger(__name__)


# 1600x900 探索走廊左右安全行走区（避开底部小按钮与右上角 HUD）
_WALK_RIGHT_ZONE: tuple[Point, Size] = (Point(1320, 610), Size(140, 180))
_WALK_LEFT_ZONE: tuple[Point, Size] = (Point(280, 610), Size(140, 180))

# 战斗结算"点击屏幕继续"的安全拟人点击区（避开失败界面中部「提升式神/阴阳师/再次挑战」按钮）
_SETTLEMENT_ZONES: tuple[tuple[Point, Size], ...] = (
    (Point(1440, 640), Size(140, 110)),
    (Point(800, 845), Size(44, 240)),
    (Point(165, 580), Size(140, 110)),
)

# 探索副本内点击返回后的退出确认按钮「确认」区域（1600x900 实测中心 968, 505）
_EXIT_CONFIRM_ZONE: tuple[Point, Size] = (Point(968, 505), Size(48, 160))

# 多尺度匹配系数，用于覆盖 3D 环绕 buff 随景深产生的缩放变化
_BUFF_SCALES: tuple[float, ...] = (0.55, 0.68, 0.82, 0.92, 1.0, 1.12, 1.25)

_STAMINA_WAN_PATTERN = re.compile(r"(\d+(?:\.\d+)?)\s*万")
_INT_PATTERN = re.compile(r"(\d+)")
_RATIO_PATTERN = re.compile(r"(\d+)\s*/\s*(\d+)")


class MonsterBuff(enum.Enum):
    """探索怪物周围 3D 环绕的三种奖励 UP buff（每只怪最多同时拥有 2 种）。"""

    EXP = "exp"    # 经验 UP 卷轴
    COIN = "coin"  # 金币 UP 金币
    DROP = "drop"  # 掉落 UP 红达摩


class StopReason(enum.Enum):
    """探索任务停止原因，便于调用方根据停止状态做后续决策（如切去结界突破）。"""

    STAMINA_CONSUMED_LIMIT = "stamina_consumed_limit"
    INSUFFICIENT_STAMINA = "insufficient_stamina"
    REALM_TICKETS_FULL = "realm_tickets_full"
    MAX_BATTLES_REACHED = "max_battles_reached"
    MAX_CHAPTERS_REACHED = "max_chapters_reached"
    NO_MORE_MONSTERS = "no_more_monsters"
    FAILED_TO_ENTER_CHAPTER = "failed_to_enter_chapter"
    UNSUPPORTED_SCENE = "unsupported_scene"


_BUFF_ELEMENT_MAP: dict[MonsterBuff, SceneElement] = {
    MonsterBuff.EXP: SceneElement.BUFF_EXPLORE_EXP,
    MonsterBuff.COIN: SceneElement.BUFF_EXPLORE_COIN,
    MonsterBuff.DROP: SceneElement.BUFF_EXPLORE_DROP,
}


@dataclass(frozen=True)
class MonsterCandidate:
    """探索走廊内识别到的一只可战斗怪物及其环绕奖励分类。"""

    battle_icon_center: Point
    buffs: frozenset[MonsterBuff]
    buff_scores: dict[MonsterBuff, float] = field(default_factory=dict)

    def matches(
        self,
        target_buffs: Optional[Iterable[MonsterBuff]],
        mode: Literal["any", "all"] = "any",
    ) -> bool:
        """判断是否满足指定的目标奖励过滤条件。"""
        if not target_buffs:
            return True
        targets = frozenset(target_buffs)
        if mode == "all":
            return targets.issubset(self.buffs)
        return bool(self.buffs & targets)


@dataclass(frozen=True)
class ExplorationConfig:
    """探索副本重复刷取与按奖励筛怪配置（内置慢网等待与重试参数）。"""

    difficulty: Literal["困难", "普通"] = "困难"

    # --- 重复刷章与停止条件 ---
    repeat_chapter: bool = True
    chapter_entry_point: Optional[Point] = None
    max_stamina_consume: Optional[int] = None
    stamina_per_battle: int = 3
    min_stamina: int = 3
    check_stamina: bool = True
    stop_on_realm_tickets_full: bool = True
    max_realm_tickets: Optional[int] = None
    max_battles: int = 0
    max_chapters: int = 0

    # --- 按 3D 环绕奖励 buff 筛怪 ---
    target_buffs: Optional[tuple[MonsterBuff, ...]] = None
    buff_match_mode: Literal["any", "all"] = "any"
    buff_match_threshold: float = 0.62
    battle_icon_threshold: float = 0.78
    boss_icon_threshold: float = 0.78
    chest_icon_threshold: float = 0.80
    attack_boss: bool = True
    buff_observe_frames: int = 3
    buff_observe_interval: float = 0.08
    exit_when_no_target_monsters: bool = True

    # --- 弱网容错：延长等待与重复重试 ---
    action_retries: int = 3
    retry_delay: float = 0.45
    scene_wait_timeout: float = 25.0
    unknown_recovery_delay: float = 4.0
    enter_timeout: float = 25.0
    battle_enter_timeout: float = 20.0
    battle_timeout: float = 300.0
    settlement_idle_ticks: int = 2

    # --- 战斗与拟人化节奏 ---
    ensure_auto_battle: bool = True
    ensure_team_locked: bool = True
    preset_team: str = ""
    bonuses: tuple[BonusType, ...] = ()
    expected_battle_duration: float = 8.0
    battle_duration_locked: bool = False
    battle_duration_alpha: float = 0.35
    min_expected_battle_duration: float = 2.0
    max_expected_battle_duration: float = 45.0
    timing_cache_path: Optional[Path] = None
    steps_per_sweep: int = 3
    max_empty_sweeps: int = 2
    poll_interval: float = 0.08
    action_delay_range: tuple[float, float] = (0.35, 0.60)
    walk_delay_range: tuple[float, float] = (0.35, 0.60)
    settle_delay_range: tuple[float, float] = (0.30, 0.55)


DEFAULT_BATTLE_TIMING_CACHE = Path("configs") / "battle_timings.json"


def load_cached_battle_duration(
    cache_path: Path, profile_key: str
) -> Optional[float]:
    """从本地缓存读取已校准锁定的阵容战斗时长（不存在或损坏时静默返回 None）。"""
    try:
        if not cache_path.exists():
            return None
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        val = raw.get(profile_key)
        if isinstance(val, (int, float)) and val > 0:
            return float(val)
    except Exception:
        return None
    return None


def save_cached_battle_duration(
    cache_path: Path, profile_key: str, duration: float
) -> None:
    """原子写入已校准锁定的阵容战斗时长，跨会话复用免重复测量。"""
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        data: dict[str, float] = {}
        if cache_path.exists():
            try:
                loaded = json.loads(cache_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = {
                        str(k): float(v)
                        for k, v in loaded.items()
                        if isinstance(v, (int, float)) and v > 0
                    }
            except Exception:
                data = {}
        data[profile_key] = round(float(duration), 2)
        tmp_path = cache_path.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp_path.replace(cache_path)
    except Exception:
        pass


class AdaptiveBattleTimer:
    """探索战斗时长校准与锁定器。

    同一阵容与御魂下阴阳师战斗耗时高度恒定：
    1. 校准期：前若干场通过实际耗时与结算点击数双向收敛到真实战斗结束点；
    2. 锁定期：收敛稳定后自动锁定预期时长，后续战斗直接跳过中段截屏/OCR 轮询，不再每场重测；
    3. 异常自解锁：仅当连续多场出现大幅偏差（如手动换御魂或持续卡顿）时才自动解锁重校准。
    """

    def __init__(
        self,
        initial_duration: float = 8.0,
        *,
        alpha: float = 0.35,
        first_alpha: float = 0.55,
        min_duration: float = 2.0,
        max_duration: float = 45.0,
        locked: bool = False,
        lock_after_samples: int = 3,
        drift_unlock_streak: int = 2,
    ) -> None:
        self.min_duration = max(0.5, float(min_duration))
        self.max_duration = max(self.min_duration, float(max_duration))
        self.alpha = min(1.0, max(0.05, float(alpha)))
        self.first_alpha = min(1.0, max(self.alpha, float(first_alpha)))
        self.expected_duration = self._clamp(float(initial_duration))
        self.locked: bool = bool(locked)
        self.lock_after_samples: int = max(0, int(lock_after_samples))
        self.drift_unlock_streak: int = max(1, int(drift_unlock_streak))
        self._drift_streak: int = 0
        self._calibration_samples: int = 0
        self.sample_count: int = 0
        self.last_observed_duration: Optional[float] = None

    @property
    def is_locked(self) -> bool:
        return self.locked

    def _clamp(self, value: float) -> float:
        return max(self.min_duration, min(self.max_duration, value))

    def _is_severe_drift(
        self,
        *,
        prev: float,
        combat_end_elapsed: Optional[float],
        settlement_taps: int,
    ) -> bool:
        if combat_end_elapsed is not None:
            return abs(float(combat_end_elapsed) - prev) >= 2.0
        return settlement_taps <= 2 or settlement_taps >= 9

    def record(
        self,
        *,
        total_duration: float,
        combat_end_elapsed: Optional[float] = None,
        settlement_taps: int = 0,
        settlement_start_elapsed: Optional[float] = None,
    ) -> float:
        """根据单场战斗观测结果更新预期战斗时长；锁定后除非连续大幅偏差，否则保持恒定。"""
        prev = self.expected_duration
        total = max(0.0, float(total_duration))

        if self.locked:
            if self._is_severe_drift(
                prev=prev,
                combat_end_elapsed=combat_end_elapsed,
                settlement_taps=settlement_taps,
            ):
                self._drift_streak += 1
                if self._drift_streak < self.drift_unlock_streak:
                    self.sample_count += 1
                    return prev
                # 连续多场大幅偏差（如换了阵容/御魂）-> 自动解锁并重新校准
                self.locked = False
                self._drift_streak = 0
                self._calibration_samples = 0
            else:
                self._drift_streak = 0
                self.sample_count += 1
                return prev

        if combat_end_elapsed is not None:
            observed = max(self.min_duration, float(combat_end_elapsed))
        elif settlement_taps <= 0:
            # 尚未点击结算即已退出，说明预期明显偏长，主动缩短
            observed = max(self.min_duration, min(total, prev * 0.85))
        elif settlement_taps <= 2:
            # 1~2 下即结算退出，说明进入结算时战斗早已结束，明显缩短
            observed = max(self.min_duration, min(total, prev * 0.82))
        elif settlement_taps <= 4:
            # 阴阳师正常结算（胜利+达摩+奖励+退场）本身需 ~4 下；<=4 下说明已落入结算期，小幅向更短试探以逼近真实出结算瞬间
            factor = 0.90 if settlement_taps == 3 else 0.94
            observed = max(self.min_duration, min(total, prev * factor))
        elif settlement_taps == 5:
            # 5 下（约 1 下提前迎击 + 4 下正常结算）为最快无空等平衡点，保持稳定不向上漂移
            observed = max(self.min_duration, total - 2.8) if total < prev else prev
        else:
            # >= 6 下说明过早切入结算连点，扣除正常结算耗时(~2.8s)并温和向上修正
            base_start = (
                float(settlement_start_elapsed)
                if settlement_start_elapsed is not None
                else prev
            )
            extra_taps = settlement_taps - 5
            estimated_combat = min(total - 2.8, base_start + extra_taps * 0.45)
            observed = max(self.min_duration, estimated_combat)

        weight = self.first_alpha if self.sample_count == 0 else self.alpha
        updated = self._clamp((1.0 - weight) * prev + weight * observed)
        self.expected_duration = updated
        self.last_observed_duration = observed
        self.sample_count += 1
        self._calibration_samples += 1
        if self.lock_after_samples > 0 and self._calibration_samples >= self.lock_after_samples and (
            abs(updated - prev) <= 0.45
            or self._calibration_samples >= self.lock_after_samples + 2
        ):
            self.locked = True
            self._drift_streak = 0
        return updated


@dataclass
class ExplorationStats:
    """探索任务运行统计与停止上下文，供上层调度做后续决策。"""

    chapters_entered: int = 0
    chapters_completed: int = 0
    battles_completed: int = 0
    walk_steps: int = 0
    initial_stamina: Optional[int] = None
    last_stamina: Optional[int] = None
    stamina_consumed: int = 0
    last_realm_tickets: Optional[tuple[int, int]] = None
    realm_tickets_gained: int = 0
    last_challenge_tickets: Optional[int] = None
    stopped_scene: Scene = Scene.UNKNOWN
    stop_reason: Optional[StopReason] = None
    detail: str = ""
    final_expected_battle_duration: Optional[float] = None
    battle_duration_locked: bool = False


