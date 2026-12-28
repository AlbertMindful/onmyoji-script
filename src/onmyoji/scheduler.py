"""零配置、全自动长时托管与作息调度模块。

提供 3 个极简节奏预设（保守 / 标准 / 高强）：
- 每日活跃时长预算、多段上线切分与段间离线休整、夜间弹性睡眠；
- 标准档单日超 10h 次日自动回落至 5~6h「回血」；
- 高强档单日满 8h 自动拉高 FATIGUED 权重，且连续运行 2~3 天后自动降级回标准；
- 跨天状态原子持久化至本地 JSON，重启后无缝衔接。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
import enum
import json
from pathlib import Path
import random
import time
from typing import Any, Callable, Literal, Optional

from onmyoji.logger import get_logger

logger = get_logger(__name__)

DEFAULT_SCHEDULE_STATE_FILE = Path("configs") / "schedule_state.json"


class ScheduleProfile(enum.Enum):
    """对外暴露的极简托管节奏档位。"""

    LIGHT = "light"
    AUTO = "auto"
    EVENT = "event"

    @property
    def label(self) -> str:
        if self is ScheduleProfile.LIGHT:
            return "保守"
        if self is ScheduleProfile.EVENT:
            return "高强"
        return "标准"


_SCHEDULE_PROFILE_ALIASES: dict[str, ScheduleProfile] = {
    "light": ScheduleProfile.LIGHT,
    "保守": ScheduleProfile.LIGHT,
    "轻度": ScheduleProfile.LIGHT,
    "medium": ScheduleProfile.AUTO,
    "auto": ScheduleProfile.AUTO,
    "标准": ScheduleProfile.AUTO,
    "中度": ScheduleProfile.AUTO,
    "自动": ScheduleProfile.AUTO,
    "heavy": ScheduleProfile.EVENT,
    "event": ScheduleProfile.EVENT,
    "高强": ScheduleProfile.EVENT,
    "重度": ScheduleProfile.EVENT,
    "活动": ScheduleProfile.EVENT,
}


def normalize_schedule_profile(
    raw: Any, default: ScheduleProfile = ScheduleProfile.AUTO
) -> ScheduleProfile:
    """将字符串或枚举安全转换为 ScheduleProfile（兼容 light/medium/heavy 及历史 auto/event 别名）。"""
    if isinstance(raw, ScheduleProfile):
        return raw
    if isinstance(raw, str):
        val = raw.strip().lower()
        matched = _SCHEDULE_PROFILE_ALIASES.get(val)
        if matched is not None:
            return matched
    return default


@dataclass(frozen=True)
class ProfileSpec:
    """单个节奏档位的底层参数规格（仅保留在代码/配置层，不渲染到 UI）。"""

    profile: ScheduleProfile
    daily_budget_hours: tuple[float, float]
    burst_prob: float
    burst_budget_hours: Optional[tuple[float, float]]
    sessions_choices: tuple[tuple[int, float], ...]
    inter_session_offline_minutes: tuple[float, float]
    nightly_sleep_hours: tuple[float, float]
    sleep_start_hour_range: tuple[float, float]  # 相对当日 00:00 的小时数，可 >24 表示次日凌晨
    expected_daily_active_hours: float
    recovery_trigger_hours: Optional[float] = None
    recovery_budget_hours: Optional[tuple[float, float]] = None
    late_fatigue_onset_hours: Optional[float] = None
    late_fatigue_weight_boost: float = 0.0
    auto_downgrade_days_range: Optional[tuple[int, int]] = None
    auto_downgrade_target: Optional[ScheduleProfile] = None


DEFAULT_PROFILE_SPECS: dict[ScheduleProfile, ProfileSpec] = {
    ScheduleProfile.LIGHT: ProfileSpec(
        profile=ScheduleProfile.LIGHT,
        daily_budget_hours=(4.0, 6.0),
        burst_prob=0.0,
        burst_budget_hours=None,
        sessions_choices=((2, 0.45), (3, 0.55)),
        inter_session_offline_minutes=(90.0, 180.0),
        nightly_sleep_hours=(7.5, 9.0),
        sleep_start_hour_range=(23.25, 24.75),  # 23:15 ~ 00:45
        expected_daily_active_hours=5.0,
    ),
    ScheduleProfile.AUTO: ProfileSpec(
        profile=ScheduleProfile.AUTO,
        daily_budget_hours=(7.0, 9.5),
        burst_prob=0.12,
        burst_budget_hours=(9.5, 11.0),
        sessions_choices=((2, 0.15), (3, 0.70), (4, 0.15)),
        inter_session_offline_minutes=(40.0, 90.0),
        nightly_sleep_hours=(6.5, 8.0),
        sleep_start_hour_range=(23.75, 25.5),  # 23:45 ~ 01:30
        expected_daily_active_hours=8.25,
        recovery_trigger_hours=10.0,
        recovery_budget_hours=(5.0, 6.0),
    ),
    ScheduleProfile.EVENT: ProfileSpec(
        profile=ScheduleProfile.EVENT,
        daily_budget_hours=(10.0, 13.0),
        burst_prob=0.15,
        burst_budget_hours=(13.0, 14.0),
        sessions_choices=((2, 0.50), (3, 0.50)),
        inter_session_offline_minutes=(20.0, 50.0),
        nightly_sleep_hours=(5.5, 7.0),
        sleep_start_hour_range=(24.5, 26.0),  # 00:30 ~ 02:00
        expected_daily_active_hours=11.5,
        late_fatigue_onset_hours=8.0,
        late_fatigue_weight_boost=0.25,
        auto_downgrade_days_range=(2, 3),
        auto_downgrade_target=ScheduleProfile.AUTO,
    ),
}


def format_quiet_offline_status(
    kind: Literal["daytime_offline", "nightly_sleep"],
    duration_seconds: float,
) -> str:
    """面向极简 TUI 的安静状态文案（不暴露秒级倒计时与内部参数）。"""
    if kind == "nightly_sleep":
        return "夜间休眠中（待明日恢复）"
    mins = max(0.0, duration_seconds / 60.0)
    if mins >= 75.0:
        half_hours = max(1.5, round((mins / 60.0) * 2.0) / 2.0)
        hours_str = f"{half_hours:.1f}".rstrip("0").rstrip(".")
        return f"离线休整中（预计约 {hours_str} 小时后上线）"
    if mins >= 45.0:
        return "离线休整中（预计约 1 小时后上线）"
    if mins >= 10.0:
        rounded_mins = max(10, int(round(mins / 10.0) * 10))
        return f"离线休整中（预计约 {rounded_mins} 分钟后上线）"
    return "离线休整中（即将上线）"


@dataclass
class DailyScheduleState:
    """持久化到本地 JSON 的跨天调度状态。"""

    date: str
    profile: str
    planned_budget_seconds: float
    active_seconds_today: float = 0.0
    is_recovery_day: bool = False
    session_budgets_seconds: list[float] = field(default_factory=list)
    current_session_index: int = 0
    current_session_active_seconds: float = 0.0
    sleep_start_iso: str = ""
    sleep_end_iso: str = ""
    event_consecutive_days: int = 0
    event_downgrade_threshold_days: int = 3
    last_day_active_seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Optional[DailyScheduleState]:
        try:
            date = str(data["date"]).strip()
            profile = normalize_schedule_profile(data.get("profile")).value
            planned = max(0.0, float(data["planned_budget_seconds"]))
            raw_sessions = data.get("session_budgets_seconds", [])
            sessions = (
                [max(60.0, float(x)) for x in raw_sessions]
                if isinstance(raw_sessions, list) and raw_sessions
                else [planned]
            )
            return cls(
                date=date,
                profile=profile,
                planned_budget_seconds=planned,
                active_seconds_today=max(0.0, float(data.get("active_seconds_today", 0.0))),
                is_recovery_day=bool(data.get("is_recovery_day", False)),
                session_budgets_seconds=sessions,
                current_session_index=max(0, int(data.get("current_session_index", 0))),
                current_session_active_seconds=max(
                    0.0, float(data.get("current_session_active_seconds", 0.0))
                ),
                sleep_start_iso=str(data.get("sleep_start_iso", "") or ""),
                sleep_end_iso=str(data.get("sleep_end_iso", "") or ""),
                event_consecutive_days=max(0, int(data.get("event_consecutive_days", 0))),
                event_downgrade_threshold_days=max(
                    2, int(data.get("event_downgrade_threshold_days", 3))
                ),
                last_day_active_seconds=max(
                    0.0, float(data.get("last_day_active_seconds", 0.0))
                ),
            )
        except Exception as exc:
            logger.warning("忽略损坏的调度状态数据: %s", exc)
            return None


@dataclass(frozen=True)
class RestDecision:
    """当前时刻是否需要离线休整或夜间休眠的判定结果。"""

    kind: Literal["none", "daytime_offline", "nightly_sleep"]
    duration_seconds: float = 0.0
    wake_at: Optional[datetime] = None
    reason: str = ""
    quiet_status: str = ""

    @property
    def should_rest(self) -> bool:
        return self.kind != "none" and self.duration_seconds > 0.0


class AutoScheduleManager:
    """全自动作息托管调度器（仅管理宏观上下线节奏，绝不削弱微观拟人）。"""

    _PERSIST_INTERVAL_SECONDS: float = 30.0

    def __init__(
        self,
        profile: ScheduleProfile = ScheduleProfile.AUTO,
        *,
        state_path: Optional[Path] = DEFAULT_SCHEDULE_STATE_FILE,
        specs: Optional[dict[ScheduleProfile, ProfileSpec]] = None,
        time_fn: Callable[[], float] = time.monotonic,
        wall_clock_fn: Callable[[], datetime] = datetime.now,
        rng: Optional[random.Random] = None,
        on_profile_changed: Optional[Callable[[ScheduleProfile], None]] = None,
    ) -> None:
        self._specs: dict[ScheduleProfile, ProfileSpec] = (
            dict(specs) if specs is not None else dict(DEFAULT_PROFILE_SPECS)
        )
        self._profile: ScheduleProfile = normalize_schedule_profile(profile)
        self._state_path: Optional[Path] = state_path
        self._now = time_fn
        self._wall_now = wall_clock_fn
        self._rng = rng or random.Random()
        self._on_profile_changed = on_profile_changed

        self._last_active_mono: float = self._now()
        self._last_persist_mono: float = self._last_active_mono
        self._late_fatigue_logged_date: str = ""
        self._state: DailyScheduleState = self._load_or_init_state()

    @property
    def profile(self) -> ScheduleProfile:
        return self._profile

    @property
    def current_spec(self) -> ProfileSpec:
        return self._specs[self._profile]

    @property
    def state(self) -> DailyScheduleState:
        return self._state

    @property
    def expected_daily_active_hours(self) -> float:
        """当前档位下用于 24h 长周期体力预估的日均活跃小时数。"""
        if self._state.planned_budget_seconds > 0:
            return self._state.planned_budget_seconds / 3600.0
        return self.current_spec.expected_daily_active_hours

    @property
    def time_fn(self) -> Callable[[], float]:
        return self._now

    @property
    def wall_clock_fn(self) -> Callable[[], datetime]:
        return self._wall_now

    def _sample_uniform(self, bounds: tuple[float, float]) -> float:
        lo, hi = bounds
        if hi <= lo:
            return max(0.0, lo)
        return self._rng.uniform(lo, hi)

    def _sample_sessions_count(self, spec: ProfileSpec) -> int:
        counts = [max(1, int(c)) for c, w in spec.sessions_choices if w > 0]
        weights = [float(w) for _, w in spec.sessions_choices if w > 0]
        if not counts:
            return 3
        return int(self._rng.choices(counts, weights=weights, k=1)[0])

    def _partition_sessions(self, total_seconds: float, count: int) -> list[float]:
        n = max(1, int(count))
        if n == 1:
            return [max(60.0, total_seconds)]
        raw_weights = [self._rng.uniform(0.75, 1.30) for _ in range(n)]
        weight_sum = sum(raw_weights)
        segments = [max(60.0, total_seconds * (w / weight_sum)) for w in raw_weights]
        return segments

    def _compute_sleep_window(
        self, day_dt: datetime, spec: ProfileSpec
    ) -> tuple[datetime, datetime]:
        day_start = day_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        start_offset_h = self._sample_uniform(spec.sleep_start_hour_range)
        duration_h = self._sample_uniform(spec.nightly_sleep_hours)
        sleep_start = day_start + timedelta(hours=start_offset_h)
        sleep_end = sleep_start + timedelta(hours=duration_h)
        return sleep_start, sleep_end

    def _parse_iso(self, iso_str: str) -> Optional[datetime]:
        if not iso_str:
            return None
        try:
            return datetime.fromisoformat(iso_str)
        except ValueError:
            return None

    def _draw_daily_budget_seconds(
        self, spec: ProfileSpec, *, is_recovery: bool
    ) -> float:
        if is_recovery and spec.recovery_budget_hours is not None:
            hours = self._sample_uniform(spec.recovery_budget_hours)
        elif (
            spec.burst_budget_hours is not None
            and spec.burst_prob > 0.0
            and self._rng.random() < spec.burst_prob
        ):
            hours = self._sample_uniform(spec.burst_budget_hours)
        else:
            hours = self._sample_uniform(spec.daily_budget_hours)
        return max(300.0, hours * 3600.0)

    def _build_fresh_day_state(
        self,
        now_dt: datetime,
        *,
        prev_state: Optional[DailyScheduleState] = None,
    ) -> DailyScheduleState:
        active_profile = self._profile
        prev_active = prev_state.active_seconds_today if prev_state is not None else 0.0
        event_days = 0
        event_threshold = 3

        # 1. Event 档防忘关自动降级检查
        if active_profile is ScheduleProfile.EVENT:
            spec_ev = self._specs[ScheduleProfile.EVENT]
            if (
                prev_state is not None
                and prev_state.profile == ScheduleProfile.EVENT.value
            ):
                event_threshold = prev_state.event_downgrade_threshold_days
                event_days = prev_state.event_consecutive_days + 1
                if (
                    spec_ev.auto_downgrade_target is not None
                    and event_days > event_threshold
                ):
                    target = spec_ev.auto_downgrade_target
                    logger.info(
                        "自动托管：高强档已连续运行 %d 天（阈值 %d 天），无缝降级回「%s」档休整",
                        prev_state.event_consecutive_days,
                        event_threshold,
                        target.label,
                    )
                    active_profile = target
                    self._profile = target
                    event_days = 0
                    if self._on_profile_changed is not None:
                        try:
                            self._on_profile_changed(target)
                        except Exception as exc:
                            logger.debug("通知档位自动降级失败: %s", exc)
            else:
                lo_d, hi_d = spec_ev.auto_downgrade_days_range or (2, 3)
                event_threshold = self._rng.randint(min(lo_d, hi_d), max(lo_d, hi_d))
                event_days = 1

        spec = self._specs[active_profile]

        # 2. Auto 档次日自动回血检查
        is_recovery = False
        if (
            prev_state is not None
            and active_profile is ScheduleProfile.AUTO
            and spec.recovery_trigger_hours is not None
            and prev_active > spec.recovery_trigger_hours * 3600.0
        ):
            is_recovery = True

        budget_sec = self._draw_daily_budget_seconds(spec, is_recovery=is_recovery)
        session_count = self._sample_sessions_count(spec)
        session_budgets = self._partition_sessions(budget_sec, session_count)

        # 若在凌晨夜间睡眠时段内首次启动，且尚无历史睡眠窗口，按前一日夜间的睡眠窗口推导
        sleep_start, sleep_end = self._compute_sleep_window(now_dt, spec)
        if prev_state is None:
            prev_day_sleep_start, prev_day_sleep_end = self._compute_sleep_window(
                now_dt - timedelta(days=1), spec
            )
            if prev_day_sleep_start <= now_dt < prev_day_sleep_end:
                sleep_start, sleep_end = prev_day_sleep_start, prev_day_sleep_end

        new_state = DailyScheduleState(
            date=now_dt.strftime("%Y-%m-%d"),
            profile=active_profile.value,
            planned_budget_seconds=budget_sec,
            active_seconds_today=0.0,
            is_recovery_day=is_recovery,
            session_budgets_seconds=session_budgets,
            current_session_index=0,
            current_session_active_seconds=0.0,
            sleep_start_iso=sleep_start.isoformat(),
            sleep_end_iso=sleep_end.isoformat(),
            event_consecutive_days=event_days,
            event_downgrade_threshold_days=event_threshold,
            last_day_active_seconds=prev_active,
        )
        logger.info(
            "自动托管：初始化 %s 计划 [档位=%s%s, 日预算=%.2fh, 分段=%d, 夜间休眠=%s~%s]",
            new_state.date,
            active_profile.label,
            "·回血日" if is_recovery else "",
            budget_sec / 3600.0,
            len(session_budgets),
            sleep_start.strftime("%H:%M"),
            sleep_end.strftime("%H:%M"),
        )
        return new_state

    def _load_or_init_state(self) -> DailyScheduleState:
        now_dt = self._wall_now()
        loaded: Optional[DailyScheduleState] = None
        if self._state_path is not None and self._state_path.exists():
            try:
                raw = json.loads(self._state_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    loaded = DailyScheduleState.from_dict(raw)
            except Exception as exc:
                logger.warning("读取托管状态文件失败 (%s): %s", self._state_path, exc)

        if loaded is not None:
            today = now_dt.strftime("%Y-%m-%d")
            sleep_start = self._parse_iso(loaded.sleep_start_iso)
            sleep_end = self._parse_iso(loaded.sleep_end_iso)
            # 跨午夜但仍处于昨晚的夜间休眠窗口内：保持原状态直至醒来
            if (
                loaded.date != today
                and sleep_start is not None
                and sleep_end is not None
                and sleep_start <= now_dt < sleep_end
            ):
                return loaded
            if loaded.date == today:
                if loaded.profile != self._profile.value:
                    self._state = loaded
                    self._rebalance_for_profile(self._profile, now_dt)
                    return self._state
                return loaded
            state = self._build_fresh_day_state(now_dt, prev_state=loaded)
            self._state = state
            self.save_state()
            return state

        state = self._build_fresh_day_state(now_dt, prev_state=None)
        self._state = state
        self.save_state()
        return state

    def save_state(self) -> None:
        """原子持久化当前调度状态到本地 JSON。"""
        if self._state_path is None:
            return
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self._state_path.with_suffix(self._state_path.suffix + ".tmp")
            tmp_path.write_text(
                json.dumps(self._state.to_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            tmp_path.replace(self._state_path)
            self._last_persist_mono = self._now()
        except Exception as exc:
            logger.warning("保存托管状态失败 (%s): %s", self._state_path, exc)

    def _rebalance_for_profile(
        self, new_profile: ScheduleProfile, now_dt: datetime
    ) -> None:
        spec = self._specs[new_profile]
        self._profile = new_profile
        budget_sec = self._draw_daily_budget_seconds(spec, is_recovery=False)
        remaining_sec = max(0.0, budget_sec - self._state.active_seconds_today)
        session_count = self._sample_sessions_count(spec)
        if remaining_sec > 0:
            sessions = self._partition_sessions(remaining_sec, session_count)
        else:
            sessions = [0.0]
        sleep_start, sleep_end = self._compute_sleep_window(now_dt, spec)

        self._state.profile = new_profile.value
        self._state.planned_budget_seconds = budget_sec
        self._state.is_recovery_day = False
        self._state.session_budgets_seconds = sessions
        self._state.current_session_index = 0
        self._state.current_session_active_seconds = 0.0
        self._state.sleep_start_iso = sleep_start.isoformat()
        self._state.sleep_end_iso = sleep_end.isoformat()
        if new_profile is ScheduleProfile.EVENT:
            lo_d, hi_d = spec.auto_downgrade_days_range or (2, 3)
            self._state.event_downgrade_threshold_days = self._rng.randint(
                min(lo_d, hi_d), max(lo_d, hi_d)
            )
            self._state.event_consecutive_days = max(1, self._state.event_consecutive_days)
        else:
            self._state.event_consecutive_days = 0
        self.save_state()
        logger.info(
            "自动托管：档位切换为「%s」（今日新预算=%.2fh，已活跃=%.2fh）",
            new_profile.label,
            budget_sec / 3600.0,
            self._state.active_seconds_today / 3600.0,
        )

    def set_profile(self, profile: ScheduleProfile) -> None:
        normalized = normalize_schedule_profile(profile)
        if normalized is self._profile and self._state.profile == normalized.value:
            return
        self._rebalance_for_profile(normalized, self._wall_now())

    def reset_active_clock(self, now_mono: Optional[float] = None) -> None:
        """重置单调时钟基点（启动队列或离线休整醒来后调用）。"""
        self._last_active_mono = self._now() if now_mono is None else float(now_mono)

    def account_active_time(self, now_mono: Optional[float] = None) -> float:
        """累计自上次统计以来的在线活跃秒数。"""
        now = self._now() if now_mono is None else float(now_mono)
        delta = max(0.0, now - self._last_active_mono)
        self._last_active_mono = now
        if delta > 0.0:
            self._state.active_seconds_today += delta
            self._state.current_session_active_seconds += delta
            if (now - self._last_persist_mono) >= self._PERSIST_INTERVAL_SECONDS:
                self.save_state()
        return delta

    def _ensure_day(self, now_dt: datetime) -> None:
        today = now_dt.strftime("%Y-%m-%d")
        if self._state.date == today:
            return
        sleep_start = self._parse_iso(self._state.sleep_start_iso)
        sleep_end = self._parse_iso(self._state.sleep_end_iso)
        # 若仍处于昨夜睡眠窗口内，等待醒来后再切新一天
        if sleep_start is not None and sleep_end is not None and sleep_start <= now_dt < sleep_end:
            return
        self._state = self._build_fresh_day_state(now_dt, prev_state=self._state)
        self.save_state()

    def get_fatigue_weight_boost(self) -> float:
        """Event 档单日累计活跃满 8h 后自动拉高 FATIGUED 权重，不削弱微观拟人。"""
        spec = self.current_spec
        if (
            spec.late_fatigue_onset_hours is None
            or spec.late_fatigue_weight_boost <= 0.0
        ):
            return 0.0
        onset_sec = spec.late_fatigue_onset_hours * 3600.0
        if self._state.active_seconds_today >= onset_sec:
            if self._late_fatigue_logged_date != self._state.date:
                self._late_fatigue_logged_date = self._state.date
                logger.info(
                    "自动托管：今日累计活跃已达 %.1fh（≥ %.1fh），自动拉高倦怠态权重 +%.2f",
                    self._state.active_seconds_today / 3600.0,
                    spec.late_fatigue_onset_hours,
                    spec.late_fatigue_weight_boost,
                )
            return spec.late_fatigue_weight_boost
        return 0.0

    def evaluate_rest(
        self,
        *,
        now_dt: Optional[datetime] = None,
        now_mono: Optional[float] = None,
    ) -> RestDecision:
        """评估当前是否需要进入夜间休眠或白天段间离线休整。"""
        self.account_active_time(now_mono)
        cur_dt = self._wall_now() if now_dt is None else now_dt
        self._ensure_day(cur_dt)

        spec = self.current_spec
        sleep_start = self._parse_iso(self._state.sleep_start_iso)
        sleep_end = self._parse_iso(self._state.sleep_end_iso)
        if sleep_start is None or sleep_end is None:
            sleep_start, sleep_end = self._compute_sleep_window(cur_dt, spec)
            self._state.sleep_start_iso = sleep_start.isoformat()
            self._state.sleep_end_iso = sleep_end.isoformat()

        # 1. 处于夜间弹性睡眠窗口内
        if sleep_start <= cur_dt < sleep_end:
            dur = (sleep_end - cur_dt).total_seconds()
            return RestDecision(
                kind="nightly_sleep",
                duration_seconds=dur,
                wake_at=sleep_end,
                reason=f"进入夜间弹性睡眠至 {sleep_end.strftime('%m-%d %H:%M')}",
                quiet_status=format_quiet_offline_status("nightly_sleep", dur),
            )

        # 2. 今日活跃预算已耗尽 -> 直接休眠至次日醒来
        if self._state.active_seconds_today >= self._state.planned_budget_seconds:
            target_wake = sleep_end
            if target_wake <= cur_dt:
                _, next_sleep_end = self._compute_sleep_window(
                    cur_dt + timedelta(days=1), spec
                )
                target_wake = next_sleep_end
            dur = max(0.0, (target_wake - cur_dt).total_seconds())
            return RestDecision(
                kind="nightly_sleep",
                duration_seconds=dur,
                wake_at=target_wake,
                reason=(
                    f"今日活跃预算已满（{self._state.active_seconds_today / 3600.0:.2f}h/"
                    f"{self._state.planned_budget_seconds / 3600.0:.2f}h），休眠至 "
                    f"{target_wake.strftime('%m-%d %H:%M')}"
                ),
                quiet_status=format_quiet_offline_status("nightly_sleep", dur),
            )

        # 3. 当前白天活跃段已跑满 -> 进入白天段间离线休整（或并入夜间睡眠）
        sessions = self._state.session_budgets_seconds or [
            self._state.planned_budget_seconds
        ]
        seg_idx = min(self._state.current_session_index, len(sessions) - 1)
        seg_budget = sessions[seg_idx]
        if (
            self._state.current_session_active_seconds >= seg_budget
            and seg_idx + 1 < len(sessions)
        ):
            offline_sec = (
                self._sample_uniform(spec.inter_session_offline_minutes) * 60.0
            )
            wake_dt = cur_dt + timedelta(seconds=offline_sec)
            if wake_dt >= sleep_start and sleep_end > cur_dt:
                dur = (sleep_end - cur_dt).total_seconds()
                return RestDecision(
                    kind="nightly_sleep",
                    duration_seconds=dur,
                    wake_at=sleep_end,
                    reason=(
                        f"第 {seg_idx + 1} 段结束且临近夜间睡眠，直接休眠至 "
                        f"{sleep_end.strftime('%m-%d %H:%M')}"
                    ),
                    quiet_status=format_quiet_offline_status("nightly_sleep", dur),
                )
            return RestDecision(
                kind="daytime_offline",
                duration_seconds=offline_sec,
                wake_at=wake_dt,
                reason=(
                    f"第 {seg_idx + 1}/{len(sessions)} 段活跃结束"
                    f"（本段 {self._state.current_session_active_seconds / 60.0:.1f} 分钟），"
                    f"离线休整 {offline_sec / 60.0:.1f} 分钟至 {wake_dt.strftime('%H:%M')}"
                ),
                quiet_status=format_quiet_offline_status("daytime_offline", offline_sec),
            )

        return RestDecision(kind="none")

    def mark_rest_completed(
        self,
        decision: RestDecision,
        *,
        now_dt: Optional[datetime] = None,
        now_mono: Optional[float] = None,
    ) -> None:
        """离线/睡眠结束后推进状态并重置活跃计时基点。"""
        self.reset_active_clock(now_mono)
        cur_dt = self._wall_now() if now_dt is None else now_dt
        if decision.kind == "daytime_offline":
            self._state.current_session_index += 1
            self._state.current_session_active_seconds = 0.0
            self.save_state()
        elif decision.kind == "nightly_sleep":
            # 醒来后确保切换到新的一天（触发次日回血 / Event 自动降级检查）
            if self._state.date != cur_dt.strftime("%Y-%m-%d"):
                self._state = self._build_fresh_day_state(
                    cur_dt, prev_state=self._state
                )
            else:
                # 同一自然日内（如凌晨启动休眠到早上醒来）：更新今晚的新睡眠窗口
                sleep_start, sleep_end = self._compute_sleep_window(
                    cur_dt, self.current_spec
                )
                self._state.sleep_start_iso = sleep_start.isoformat()
                self._state.sleep_end_iso = sleep_end.isoformat()
            self.save_state()
