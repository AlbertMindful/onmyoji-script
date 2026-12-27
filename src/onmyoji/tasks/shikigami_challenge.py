"""式神挑战（式神碎片）自动刷取模块（支持从探索章节切换进入或从悬赏封印跳转后直接挑战）。"""

from __future__ import annotations

from dataclasses import dataclass, field
import enum
import random
import time
from typing import Callable, Optional, Sequence

import numpy as np

from ..bot import Bot
from ..exceptions import TemplateNotExistedError
from ..humanizer import pick_settlement_click_zone
from ..logger import get_logger
from ..ocr_engine import ocr as ocr_engine
from ..types.scene import Scene, SceneElement
from ..types.types import Point, Size
from .battle_preset import apply_battle_preset, raise_if_preset_not_found
from .exploration import parse_stamina

BattlePrepareHook = Callable[[Bot], None]


def parse_int(text: str) -> Optional[int]:
    return parse_stamina(text)


def _is_battle_running_frame(screen: np.ndarray) -> bool:
    # 检查左下角「自动」或「2x」战斗中文字区域
    if screen is None or screen.ndim != 3:
        return False
    h, w = screen.shape[:2]
    if h < 860 or w < 200:
        return False
    res = ocr_engine.recognize(screen[735:865, 35:200])
    if not res:
        return False
    joined = "".join(str(item.text) for item in res)
    return any(k in joined for k in ("自动", "手动", "2x", "1x", "2X", "1X"))

logger = get_logger(__name__)

# 探索章节弹窗左侧「挑战 / 式神碎片」页签按钮坐标
CHALLENGE_TAB_CENTER: Point = Point(132, 562)
CHALLENGE_TAB_SIZE: Size = Size(height=52, width=160)

# 式神挑战页顶部挑战券余额 OCR 区域
CHALLENGE_TICKET_OCR_ROI: tuple[int, int, int, int] = (755, 10, 865, 65)

# 式神挑战页右侧式神槽位（通常 1~3 个，垂直排列）
SHIKIGAMI_SLOT_CENTERS: tuple[Point, ...] = (
    Point(1435, 188),
    Point(1435, 298),
    Point(1435, 408),
)
# 中央立绘附近式神名称 OCR 区域（如「帚神」）
SHIKIGAMI_NAME_OCR_ROI: tuple[int, int, int, int] = (340, 140, 440, 340)

# 结算安全点击区
SETTLEMENT_TAP_CENTER: Point = Point(1440, 640)
SETTLEMENT_TAP_SIZE: Size = Size(140, 110)


class ShikigamiChallengeStopReason(enum.Enum):
    MAX_BATTLES_REACHED = "max_battles_reached"
    INSUFFICIENT_TICKETS = "insufficient_tickets"
    TICKETS_CONSUMED_LIMIT = "tickets_consumed_limit"
    BATTLE_DEFEAT = "battle_defeat"
    SHIKIGAMI_NOT_FOUND = "shikigami_not_found"
    UNSUPPORTED_SCENE = "unsupported_scene"
    INTERRUPTED = "interrupted"


@dataclass(frozen=True)
class ShikigamiChallengeConfig:
    """式神挑战（式神碎片）运行配置。

    Attributes:
        chapter_name: 所属探索章节名（如 ``"第五章"``），留空时使用当前已打开章节。
        shikigami_name: 目标式神名（如 ``"帚神"``），留空或 ``use_current_selection=True`` 时直接挑战当前选中式神。
        use_current_selection: 为 True 时直接复用当前式神挑战页的选中状态（适用于悬赏封印跳转）。
        max_battles: 最大战斗次数，``0`` 表示不限制次数。
        min_tickets: 最低保留挑战券阈值（单次消耗 1 张挑战券）。
        max_tickets_consume: 最大允许消耗挑战券数，``None`` 表示不限制。
        stop_on_defeat: 战败后是否立即停止。
        preset_team: 战斗前切换的队伍预设（支持 ``"分组/队伍"`` 或 ``"队伍名"``）。
    """

    chapter_name: str = ""
    shikigami_name: str = ""
    use_current_selection: bool = False
    max_battles: int = 1
    min_tickets: int = 1
    max_tickets_consume: Optional[int] = None
    stop_on_defeat: bool = True
    preset_team: str = ""
    action_retries: int = 3
    scene_wait_timeout: float = 12.0
    battle_timeout: float = 240.0
    poll_interval: float = 0.25
    click_delay_range: tuple[float, float] = (0.35, 0.65)
    settlement_tap_interval: float = 0.40
    max_consecutive_unknown: int = 20


@dataclass
class ShikigamiChallengeStats:
    """式神挑战运行统计结果。"""

    chapter_name: str = ""
    shikigami_name: str = ""
    battles_completed: int = 0
    battles_lost: int = 0
    tickets_consumed: int = 0
    initial_tickets: Optional[int] = None
    last_tickets: Optional[int] = None
    stop_reason: Optional[ShikigamiChallengeStopReason] = None
    stopped_scene: Scene = Scene.UNKNOWN
    detail: str = ""
    notes: list[str] = field(default_factory=list)


class ShikigamiChallengeRunner:
    """式神挑战（式神碎片）自动刷取运行器（支持独立运行与悬赏封印复用）。"""

    def __init__(
        self,
        bot: Bot,
        config: Optional[ShikigamiChallengeConfig] = None,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
        time_fn: Callable[[], float] = time.monotonic,
        rng: Optional[random.Random] = None,
        on_battle_prepare: Optional[BattlePrepareHook] = None,
    ) -> None:
        self.bot = bot
        self.config = config or ShikigamiChallengeConfig()
        self._sleep = sleep_fn
        self._now = time_fn
        self._rng = rng or random.Random()
        self._on_battle_prepare = on_battle_prepare
        self._preset_team_applied = False
        self.stats: Optional[ShikigamiChallengeStats] = None

    def _human_pause(self, delay_range: tuple[float, float]) -> None:
        lo, hi = delay_range
        if hi <= 0:
            return
        duration = lo if hi <= lo else self._rng.uniform(lo, hi)
        if duration > 0:
            self._sleep(duration)

    def _tap_settlement_area(self) -> None:
        center, area = pick_settlement_click_zone(self._rng)
        self.bot.controller.click(center, area)

    def _settlement_pause(self) -> None:
        base = float(self.config.settlement_tap_interval)
        if base <= 0:
            return
        self._human_pause((base * 0.75, base * 1.35))

    def _wait_for_scenes_with_frame(
        self,
        targets: Sequence[Scene],
        timeout: Optional[float] = None,
    ) -> tuple[Scene, Optional[np.ndarray]]:
        limit = self.config.scene_wait_timeout if timeout is None else timeout
        deadline = self._now() + limit
        last_scene = Scene.UNKNOWN
        last_screen: Optional[np.ndarray] = None
        while True:
            last_scene, last_screen = self.bot.detect_current_scene()
            if last_scene in targets:
                return last_scene, last_screen
            if self._now() >= deadline:
                return last_scene, last_screen
            self._sleep(self.config.poll_interval)

    def _read_tickets(self, screen: Optional[np.ndarray]) -> Optional[int]:
        if screen is None or screen.ndim != 3:
            return None
        x1, y1, x2, y2 = CHALLENGE_TICKET_OCR_ROI
        h, w = screen.shape[:2]
        if y2 > h or x2 > w:
            return None
        res = ocr_engine.recognize(screen[y1:y2, x1:x2])
        if not res:
            return None
        return parse_int("".join(str(item.text) for item in res))

    def _read_selected_shikigami_name(self, screen: Optional[np.ndarray]) -> str:
        if screen is None or screen.ndim != 3:
            return ""
        x1, y1, x2, y2 = SHIKIGAMI_NAME_OCR_ROI
        h, w = screen.shape[:2]
        if y2 > h or x2 > w:
            return ""
        res = ocr_engine.recognize(screen[y1:y2, x1:x2])
        if not res:
            return ""
        return "".join(str(item.text) for item in res)

    def _select_shikigami_if_needed(
        self,
        screen: Optional[np.ndarray],
    ) -> tuple[bool, Optional[np.ndarray]]:
        target = self.config.shikigami_name.strip()
        if not target or self.config.use_current_selection:
            return True, screen

        cur_screen = screen
        if target in self._read_selected_shikigami_name(cur_screen):
            return True, cur_screen

        for slot_pt in SHIKIGAMI_SLOT_CENTERS:
            self.bot.controller.click(slot_pt, Size(80, 64))
            self._human_pause(self.config.click_delay_range)
            _, cur_screen = self.bot.detect_current_scene()
            if target in self._read_selected_shikigami_name(cur_screen):
                return True, cur_screen

        return False, cur_screen

    def _refresh_resources(
        self,
        stats: ShikigamiChallengeStats,
        screen: Optional[np.ndarray],
    ) -> None:
        tickets = self._read_tickets(screen)
        if tickets is not None:
            if stats.initial_tickets is None:
                stats.initial_tickets = tickets
            stats.last_tickets = tickets

    def _compute_tickets_consumed(self, stats: ShikigamiChallengeStats) -> int:
        fallback = stats.battles_completed
        if stats.initial_tickets is not None and stats.last_tickets is not None:
            diff = stats.initial_tickets - stats.last_tickets
            if diff >= 0 and diff >= fallback:
                return diff
        return fallback

    def _check_stop_conditions(
        self,
        stats: ShikigamiChallengeStats,
        screen: Optional[np.ndarray],
    ) -> Optional[ShikigamiChallengeStopReason]:
        self._refresh_resources(stats, screen)
        stats.tickets_consumed = self._compute_tickets_consumed(stats)

        if self.config.max_battles > 0 and stats.battles_completed >= self.config.max_battles:
            return ShikigamiChallengeStopReason.MAX_BATTLES_REACHED

        if (
            self.config.max_tickets_consume is not None
            and stats.tickets_consumed >= self.config.max_tickets_consume
        ):
            return ShikigamiChallengeStopReason.TICKETS_CONSUMED_LIMIT

        if (
            self.config.min_tickets > 0
            and stats.last_tickets is not None
            and stats.last_tickets < self.config.min_tickets
        ):
            return ShikigamiChallengeStopReason.INSUFFICIENT_TICKETS

        return None

    def _engage_challenge(self, screen: Optional[np.ndarray]) -> bool:
        for _ in range(max(1, self.config.action_retries)):
            try:
                if screen is not None:
                    self.bot.click_scene_element(
                        SceneElement.BTN_SHIKIGAMI_CHALLENGE,
                        screen=screen,
                    )
                else:
                    self.bot.click_scene_element(SceneElement.BTN_SHIKIGAMI_CHALLENGE)
            except TemplateNotExistedError:
                _, screen = self.bot.detect_current_scene()
                self._sleep(self.config.poll_interval)
                continue
            self._human_pause(self.config.click_delay_range)
            return True
        return False

    def _prepare_before_ready(self) -> None:
        if self.config.preset_team.strip() and not self._preset_team_applied:
            preset_res = apply_battle_preset(
                self.bot,
                Scene.BATTLE_PREPARE,
                self.config.preset_team,
                action_retries=self.config.action_retries,
                sleep_fn=self._sleep,
                time_fn=self._now,
            )
            raise_if_preset_not_found(preset_res, self.config.preset_team)
            self._preset_team_applied = True
        if self._on_battle_prepare is not None:
            self._on_battle_prepare(self.bot)

    def _handle_battle(self) -> tuple[Scene, bool]:
        """处理式神挑战单次战斗并等待回到式神挑战页。"""
        deadline = self._now() + self.config.battle_timeout
        battle_started = False
        lost = False
        unknown_streak = 0

        while self._now() < deadline:
            scene, screen = self.bot.detect_current_scene()

            if scene == Scene.SHIKIGAMI_CHALLENGE:
                if battle_started:
                    return scene, lost
                self._sleep(self.config.poll_interval)
                continue

            if scene == Scene.BATTLE_PREPARE:
                battle_started = True
                unknown_streak = 0
                self._prepare_before_ready()
                try:
                    self.bot.click_scene_element(SceneElement.BTN_BATTLE_PREPARE)
                except TemplateNotExistedError:
                    pass
                self._human_pause(self.config.click_delay_range)
                continue

            if scene == Scene.BATTLE_DEFEAT:
                battle_started = True
                lost = True
                unknown_streak = 0
                if hasattr(self.bot, "dismiss_battle_defeat"):
                    self.bot.dismiss_battle_defeat()
                else:
                    self._tap_settlement_area()
                self._settlement_pause()
                continue

            if scene == Scene.UNKNOWN:
                if screen is not None and _is_battle_running_frame(screen):
                    battle_started = True
                    unknown_streak = 0
                    self._sleep(max(0.5, self.config.poll_interval * 2))
                    continue
                if battle_started:
                    self._tap_settlement_area()
                    self._settlement_pause()
                    unknown_streak += 1
                    continue
                unknown_streak += 1
                if unknown_streak >= self.config.max_consecutive_unknown:
                    return Scene.UNKNOWN, lost
                self._sleep(self.config.poll_interval)
                continue

            if battle_started:
                return scene, lost
            self._sleep(self.config.poll_interval)

        return Scene.UNKNOWN, lost

    def run(self) -> ShikigamiChallengeStats:
        """执行式神挑战（式神碎片）自动刷取主循环。"""
        stats = ShikigamiChallengeStats(
            chapter_name=self.config.chapter_name.strip(),
            shikigami_name=self.config.shikigami_name.strip(),
        )
        self.stats = stats
        self._preset_team_applied = False

        scene, screen = self._wait_for_scenes_with_frame(
            (Scene.SHIKIGAMI_CHALLENGE, Scene.EXPLORATION_CHAPTER)
        )

        # 如果位于探索章节页，点击左侧「挑战 / 式神碎片」切换至式神挑战页
        if scene == Scene.EXPLORATION_CHAPTER:
            self.bot.controller.click(CHALLENGE_TAB_CENTER, CHALLENGE_TAB_SIZE)
            self._human_pause(self.config.click_delay_range)
            scene, screen = self._wait_for_scenes_with_frame(
                (Scene.SHIKIGAMI_CHALLENGE,), timeout=5.0
            )

        if scene != Scene.SHIKIGAMI_CHALLENGE:
            stats.stop_reason = ShikigamiChallengeStopReason.UNSUPPORTED_SCENE
            stats.stopped_scene = scene
            stats.detail = f"unsupported_start_scene:{scene.name}"
            return stats

        ok, screen = self._select_shikigami_if_needed(screen)
        if not ok:
            stats.stop_reason = ShikigamiChallengeStopReason.SHIKIGAMI_NOT_FOUND
            stats.stopped_scene = Scene.SHIKIGAMI_CHALLENGE
            stats.detail = f"shikigami_not_found:{stats.shikigami_name}"
            return stats

        if self.config.preset_team.strip():
            preset_res = apply_battle_preset(
                self.bot,
                Scene.SHIKIGAMI_CHALLENGE,
                self.config.preset_team,
                action_retries=self.config.action_retries,
                sleep_fn=self._sleep,
                time_fn=self._now,
            )
            raise_if_preset_not_found(preset_res, self.config.preset_team)
            self._preset_team_applied = True
            _, screen = self.bot.detect_current_scene()

        while True:
            stop_reason = self._check_stop_conditions(stats, screen)
            if stop_reason is not None:
                stats.stop_reason = stop_reason
                stats.stopped_scene = Scene.SHIKIGAMI_CHALLENGE
                return stats

            if not self._engage_challenge(screen):
                stats.stop_reason = ShikigamiChallengeStopReason.UNSUPPORTED_SCENE
                stats.stopped_scene = Scene.SHIKIGAMI_CHALLENGE
                stats.detail = "failed_to_click_challenge"
                return stats

            after_scene, lost = self._handle_battle()
            if lost:
                stats.battles_lost += 1
                if self.config.stop_on_defeat:
                    stats.stop_reason = ShikigamiChallengeStopReason.BATTLE_DEFEAT
                    stats.stopped_scene = after_scene
                    return stats
            else:
                stats.battles_completed += 1

            stats.tickets_consumed = self._compute_tickets_consumed(stats)

            if after_scene != Scene.SHIKIGAMI_CHALLENGE:
                scene, screen = self._wait_for_scenes_with_frame(
                    (Scene.SHIKIGAMI_CHALLENGE,), timeout=4.0
                )
                if scene != Scene.SHIKIGAMI_CHALLENGE:
                    stats.stop_reason = (
                        ShikigamiChallengeStopReason.MAX_BATTLES_REACHED
                        if (
                            self.config.max_battles > 0
                            and stats.battles_completed >= self.config.max_battles
                        )
                        else ShikigamiChallengeStopReason.UNSUPPORTED_SCENE
                    )
                    stats.stopped_scene = scene
                    return stats
            else:
                _, screen = self.bot.detect_current_scene()
