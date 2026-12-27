from __future__ import annotations

from dataclasses import dataclass
import enum
import random
import time
from typing import Callable, Optional

import cv2
import numpy as np

from onmyoji.bot import Bot
from onmyoji.exceptions import TargetNotNavigatedError, TemplateNotExistedError
from onmyoji.logger import get_logger
from onmyoji.mapping import TEMPLATES
from onmyoji.tasks.battle_preset import apply_battle_preset, raise_if_preset_not_found
from onmyoji.tasks.bonus import BonusType
from onmyoji.tasks.equip_souls import _ocr_roi
from onmyoji.tasks.exploration import parse_realm_tickets
from onmyoji.types.scene import Scene, SceneElement
from onmyoji.types.template import Template
from onmyoji.types.types import Point, Size

logger = get_logger(__name__)


# 1600x900 结界突破 3x3 九宫格每张卡片的精确边界（列 x 范围、行 y 范围）
_GRID_COLS: tuple[tuple[int, int], ...] = (
    (190, 585),
    (602, 998),
    (1016, 1412),
)
_GRID_ROWS: tuple[tuple[int, int], ...] = (
    (182, 330),
    (348, 496),
    (515, 663),
)

# 刷新确认弹窗中“确定”按钮区域（1600x900）
_REFRESH_CONFIRM_ZONE: tuple[Point, Size] = (Point(950, 540), Size(60, 150))

# 战斗胜利/失败结算安全点击区（刻意避开失败界面中部「提升式神/阴阳师/再次挑战」按钮区）
_SETTLEMENT_ZONES: tuple[tuple[Point, Size], ...] = (
    (Point(1440, 640), Size(140, 110)),
    (Point(800, 845), Size(44, 240)),
    (Point(165, 580), Size(140, 110)),
)

# 3/6/9 胜阶段奖励弹窗（「祝」福袋 + 「点击屏幕继续」）的安全关闭点击区
# 刻意避开中上部奖励图标区，防止误点道具触发说明浮窗
_REWARD_DISMISS_ZONES: tuple[tuple[Point, Size], ...] = (
    (Point(800, 862), Size(36, 260)),
    (Point(1220, 860), Size(36, 180)),
)

# 误点结界突破玩家头像后弹出的个人主页/名片弹窗（1600x900）
_PROFILE_BUTTON_ROI: tuple[Point, Point] = (Point(200, 280), Point(380, 660))
_PROFILE_BUTTON_KEYWORDS: tuple[str, ...] = (
    "发送消息",
    "加为好友",
    "个人空间",
    "邀请入会",
    "友人帐",
)
# 个人主页弹窗外侧空白暗色背景安全关闭区
_PROFILE_DISMISS_ZONES: tuple[tuple[Point, Size], ...] = (
    (Point(95, 115), Size(50, 70)),
    (Point(800, 862), Size(32, 220)),
)

# 结界卡片安全点击偏移：头像在卡片左侧约 125px，向右偏移 65px 落到右侧名称/勋章区
_CARD_CLICK_OFFSET_X: int = 65
_CARD_CLICK_AREA: Size = Size(76, 130)


class RealmRaidStopReason(enum.Enum):
    """结界突破停止原因，便于上层脚本做后续流转决策。"""

    NO_TICKETS = "no_tickets"
    MAX_BATTLES_REACHED = "max_battles_reached"
    MAX_ROUNDS_REACHED = "max_rounds_reached"
    REFRESH_ON_COOLDOWN = "refresh_on_cooldown"
    ALL_TARGETS_EXHAUSTED = "all_targets_exhausted"
    UNSUPPORTED_SCENE = "unsupported_scene"


@dataclass(frozen=True)
class RealmTarget:
    """九宫格中的单个结界突破目标。"""

    row: int
    col: int
    center: Point
    is_broken: bool
    broken_score: float = 0.0

    @property
    def slot(self) -> tuple[int, int]:
        return (self.row, self.col)


@dataclass(frozen=True)
class RealmRaidConfig:
    """结界突破自动运行配置（内置慢网等待与重试容错参数）。"""

    max_battles: int = 0
    max_rounds: int = 0
    min_tickets: int = 1
    auto_refresh: bool = True
    max_attempts_per_target: int = 2
    refresh_on_target_failed: bool = True
    skip_failed_targets: bool = True
    auto_navigate: bool = False
    ensure_auto_battle: bool = True
    ensure_team_locked: bool = True
    preset_team: str = ""
    bonuses: tuple[BonusType, ...] = ()
    broken_threshold: float = 0.75
    reward_popup_threshold: float = 0.78

    # --- 弱网容错：延长等待与重复重试 ---
    action_retries: int = 3
    retry_delay: float = 0.45
    scene_wait_timeout: float = 25.0
    unknown_recovery_delay: float = 4.0
    attack_popup_timeout: float = 10.0
    battle_enter_timeout: float = 20.0
    battle_timeout: float = 300.0
    settlement_idle_ticks: int = 2

    poll_interval: float = 0.10
    action_delay_range: tuple[float, float] = (0.35, 0.60)
    settle_delay_range: tuple[float, float] = (0.30, 0.55)


@dataclass
class RealmRaidStats:
    """结界突破运行统计。"""

    battles_attempted: int = 0
    battles_won: int = 0
    battles_lost: int = 0
    refreshes: int = 0
    last_tickets: Optional[tuple[int, int]] = None
    stopped_scene: Scene = Scene.UNKNOWN
    stop_reason: Optional[RealmRaidStopReason] = None


def scan_realm_targets(
    screen: np.ndarray,
    *,
    broken_template: Optional[np.ndarray] = None,
    threshold: float = 0.75,
) -> list[RealmTarget]:
    """扫描 3x3 结界突破面板，识别每一格是否已攻破（带有「破」印章）。"""
    if broken_template is None:
        tmpl = TEMPLATES[SceneElement.ICON_REALM_BROKEN]
        assert isinstance(tmpl, Template)
        broken_template = tmpl.image

    h, w = screen.shape[:2]
    th, tw = broken_template.shape[:2]
    targets: list[RealmTarget] = []

    for r, (y1, y2) in enumerate(_GRID_ROWS):
        for c, (x1, x2) in enumerate(_GRID_COLS):
            cy1, cy2 = max(0, y1), min(h, y2)
            cx1, cx2 = max(0, x1), min(w, x2)
            cell = screen[cy1:cy2, cx1:cx2]
            if cell.shape[0] < th or cell.shape[1] < tw:
                score = 0.0
            else:
                res = cv2.matchTemplate(cell, broken_template, cv2.TM_CCOEFF_NORMED)
                score = float(res.max())
            targets.append(
                RealmTarget(
                    row=r,
                    col=c,
                    center=Point((x1 + x2) // 2, (y1 + y2) // 2),
                    is_broken=score >= threshold,
                    broken_score=score,
                )
            )
    return targets


def detect_realm_reward_popup(
    screen: np.ndarray,
    *,
    reward_template: Optional[np.ndarray] = None,
    threshold: float = 0.78,
) -> bool:
    """检测结界突破 3/6/9 胜阶段奖励弹窗（红底「祝」福袋）。"""
    if reward_template is None:
        tmpl = TEMPLATES.get(SceneElement.ICON_REALM_REWARD)
        if not isinstance(tmpl, Template) or not tmpl.path.exists():
            return False
        reward_template = tmpl.image

    if (
        screen.shape[0] < reward_template.shape[0]
        or screen.shape[1] < reward_template.shape[1]
    ):
        return False
    res = cv2.matchTemplate(screen, reward_template, cv2.TM_CCOEFF_NORMED)
    return float(res.max()) >= threshold


def detect_player_profile_popup(screen: np.ndarray) -> bool:
    """检测是否误点结界玩家头像弹出了个人主页/名片弹窗。"""
    if screen is None or getattr(screen, "ndim", 0) < 2:
        return False
    h, w = screen.shape[:2]
    if h < 660 or w < 380:
        return False
    try:
        items = _ocr_roi(screen, _PROFILE_BUTTON_ROI)
    except Exception:
        return False
    hits = 0
    for item in items:
        txt = (item.text or "").strip()
        if any(kw in txt for kw in _PROFILE_BUTTON_KEYWORDS):
            hits += 1
    return hits >= 2


class RealmRaidRunner:
    """阴阳师个人结界突破拟人自动化模块（含弱网等待与重试容错）。"""

    def __init__(
        self,
        bot: Bot,
        config: Optional[RealmRaidConfig] = None,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
        time_fn: Callable[[], float] = time.monotonic,
        rng: Optional[random.Random] = None,
        target_scanner: Optional[Callable[[np.ndarray], list[RealmTarget]]] = None,
    ) -> None:
        self.bot = bot
        self.config = config or RealmRaidConfig()
        self._sleep = sleep_fn
        self._now = time_fn
        self._rng = rng or random.Random()
        self._target_scanner = target_scanner
        self._preset_team_applied: bool = False

    def _human_pause(self, delay_range: tuple[float, float]) -> None:
        low, high = delay_range
        if high <= 0:
            return
        mean = (low + high) / 2.0
        sigma = max((high - low) / 6.0, 1e-6)
        delay = max(low, min(high, self._rng.gauss(mean, sigma)))
        self._sleep(delay)

    def _supports_frame_reuse(self) -> bool:
        return isinstance(getattr(self.bot, "_bot", self.bot), Bot)

    def _exists_on_frame(
        self,
        element: SceneElement,
        screen: Optional[np.ndarray],
        *,
        text: Optional[str] = None,
        is_precise: bool = True,
    ) -> bool:
        if screen is not None and self._supports_frame_reuse():
            return self.bot.exists_scene_element(
                element, text=text, is_precise=is_precise, screen=screen
            )
        return self.bot.exists_scene_element(
            element, text=text, is_precise=is_precise
        )

    def _click_on_frame(
        self,
        element: SceneElement,
        screen: Optional[np.ndarray],
        *,
        text: Optional[str] = None,
        is_precise: bool = True,
    ) -> Point:
        if screen is not None and self._supports_frame_reuse():
            return self.bot.click_scene_element(
                element, text=text, is_precise=is_precise, screen=screen
            )
        return self.bot.click_scene_element(
            element, text=text, is_precise=is_precise
        )

    def _get_text_on_frame(
        self, element: SceneElement, screen: Optional[np.ndarray]
    ) -> Optional[str]:
        if screen is not None and self._supports_frame_reuse():
            return self.bot.get_current_text_on_scene_element(element, screen=screen)
        return self.bot.get_current_text_on_scene_element(element)

    def _is_reward_popup_visible(self, screen: np.ndarray) -> bool:
        if detect_realm_reward_popup(
            screen, threshold=self.config.reward_popup_threshold
        ):
            return True
        # 兜底检测底部「点击屏幕继续」文字（复用当前帧，覆盖 9 胜达摩或开合动画帧）
        continue_text = self._get_text_on_frame(
            SceneElement.OCR_REALM_REWARD_CONTINUE, screen
        )
        if continue_text and ("点击" in continue_text or "继续" in continue_text):
            return True
        return False

    def _dismiss_milestone_reward_if_present(
        self, screen: np.ndarray, *, max_taps: int = 6
    ) -> tuple[bool, np.ndarray]:
        """若存在 3/6/9 胜阶段奖励弹窗（含道具说明浮窗），点击底部安全区关闭直至恢复正常九宫格。"""
        dismissed = False
        current = screen
        for tap_idx in range(max_taps):
            if not self._is_reward_popup_visible(current):
                break
            if tap_idx == 0:
                logger.info("检测到结界突破 3/6/9 胜阶段奖励弹窗，点击屏幕继续关闭")
            dismissed = True
            center, area = self._rng.choice(_REWARD_DISMISS_ZONES)
            self.bot.controller.click(center, area)
            self._human_pause(self.config.settle_delay_range)
            _, current = self.bot.detect_current_scene()
        return dismissed, current

    def _dismiss_player_profile_if_present(
        self, screen: np.ndarray, *, max_taps: int = 3
    ) -> tuple[bool, np.ndarray]:
        """若误点玩家头像弹出了个人主页/名片弹窗，点击弹窗外侧空白处关闭。"""
        dismissed = False
        current = screen
        for tap_idx in range(max_taps):
            if not detect_player_profile_popup(current):
                break
            if tap_idx == 0:
                logger.warning("检测到误点头像弹出的玩家个人主页弹窗，点击空白处关闭")
            dismissed = True
            center, area = self._rng.choice(_PROFILE_DISMISS_ZONES)
            self.bot.controller.click(center, area)
            self._human_pause(self.config.settle_delay_range)
            _, current = self.bot.detect_current_scene()
        return dismissed, current

    def _wait_for_realm_scene(
        self, timeout: Optional[float] = None
    ) -> tuple[Scene, np.ndarray]:
        """在网络卡顿或过场（Scene.UNKNOWN）时持续等待，并自动关闭误触主页、未知界面或 3/6/9 胜奖励弹窗。"""
        limit = self.config.scene_wait_timeout if timeout is None else timeout
        deadline = self._now() + max(0.0, limit)
        unknown_since: Optional[float] = None
        recovered_unknown = False
        scene, screen = self.bot.detect_current_scene()
        while scene in (Scene.UNKNOWN, Scene.BATTLE_DEFEAT) and self._now() < deadline:
            if scene == Scene.BATTLE_DEFEAT:
                unknown_since = None
                if hasattr(self.bot, "dismiss_battle_defeat"):
                    self.bot.dismiss_battle_defeat()
                else:
                    self._tap_settlement_area()
            else:
                dismissed, screen = self._dismiss_player_profile_if_present(screen)
                if dismissed:
                    unknown_since = None
                else:
                    now = self._now()
                    if unknown_since is None:
                        unknown_since = now
                    if (
                        not recovered_unknown
                        and hasattr(self.bot, "recover_from_unknown_scene")
                        and (now - unknown_since) >= self.config.unknown_recovery_delay
                    ):
                        logger.warning(
                            "结界突破持续滞留未知场景 %.1fs，尝试通过退出按钮/空白区自动恢复...",
                            now - unknown_since,
                        )
                        self.bot.recover_from_unknown_scene()
                        recovered_unknown = True
                        unknown_since = None
                    else:
                        self._sleep(self.config.poll_interval)
            scene, screen = self.bot.detect_current_scene()
        if scene == Scene.REALM_RAID:
            _, screen = self._dismiss_milestone_reward_if_present(screen)
        return scene, screen

    def _navigate_to_realm_with_retry(self) -> None:
        attempts = max(1, self.config.action_retries)
        for attempt in range(attempts):
            scene, _ = self._wait_for_realm_scene()
            if scene == Scene.REALM_RAID:
                return
            try:
                self.bot.navigate_to(Scene.REALM_RAID)
                return
            except (TargetNotNavigatedError, TimeoutError):
                if attempt + 1 >= attempts:
                    raise
                if self.config.retry_delay > 0:
                    self._sleep(self.config.retry_delay)

    def _scan_targets(self, screen: np.ndarray) -> list[RealmTarget]:
        if self._target_scanner is not None:
            return self._target_scanner(screen)
        return scan_realm_targets(screen, threshold=self.config.broken_threshold)

    def _read_tickets(
        self, stats: RealmRaidStats, screen: Optional[np.ndarray] = None
    ) -> Optional[tuple[int, int]]:
        text = self._get_text_on_frame(SceneElement.OCR_REALM_RAID_TICKET, screen)
        tickets = parse_realm_tickets(text)
        if tickets is not None:
            stats.last_tickets = tickets
        return stats.last_tickets

    def _tap_settlement_area(self) -> None:
        center, area = self._rng.choice(_SETTLEMENT_ZONES)
        self.bot.controller.click(center, area)
        self._human_pause(self.config.settle_delay_range)

    @staticmethod
    def _extract_auto_roi(screen: Optional[np.ndarray]) -> Optional[np.ndarray]:
        if screen is None or screen.ndim < 2:
            return None
        tmpl = TEMPLATES.get(SceneElement.OCR_BATTLE_AUTO)
        if tmpl is None or not hasattr(tmpl, "roi"):
            return None
        p1, p2 = tmpl.roi
        h, w = screen.shape[:2]
        if p2.y > h or p2.x > w or p2.y <= p1.y or p2.x <= p1.x:
            return None
        return screen[p1.y : p2.y, p1.x : p2.x]

    def _prepare_before_ready(self) -> None:
        """未固定阵容进入战斗准备界面时，通过准备界面统一预设切换阵容与御魂（结界突破不可在准备界面开加成）。"""
        spec = self.config.preset_team.strip()
        if spec and not getattr(self, "_preset_team_applied", False):
            preset_res = apply_battle_preset(
                self.bot,
                Scene.BATTLE_PREPARE,
                spec,
                action_retries=self.config.action_retries,
                sleep_fn=self._sleep,
                time_fn=self._now,
            )
            raise_if_preset_not_found(preset_res, spec)
            self._preset_team_applied = True

    def _handle_battle(self) -> Scene:
        """接管结界突破战斗直到回到结界突破主界面（单帧复用 + 自动按钮像素缓存跳过冗余 OCR）。"""
        start = self._now()
        battle_started = False
        auto_confirmed = False
        auto_roi_ref: Optional[np.ndarray] = None
        manual_streak = 0
        auto_toggle_attempts = 0
        idle_ticks = 0
        min_idle = max(1, self.config.settlement_idle_ticks)

        while self._now() - start < self.config.battle_timeout:
            scene, screen = self.bot.detect_current_scene()
            if scene == Scene.REALM_RAID:
                self._human_pause(self.config.action_delay_range)
                return scene

            if scene == Scene.BATTLE_DEFEAT:
                if self._exists_on_frame(SceneElement.BTN_BATTLE_RETRY_CANCEL, screen):
                    logger.info("检测到战斗失败「是否再次挑战？」弹窗，点击「取消」")
                    self._human_pause(self.config.action_delay_range)
                    try:
                        self._click_on_frame(SceneElement.BTN_BATTLE_RETRY_CANCEL, screen)
                    except TemplateNotExistedError:
                        pass
                else:
                    self._tap_settlement_area()
                continue

            if self._exists_on_frame(SceneElement.BTN_BATTLE_PREPARE, screen):
                self._prepare_before_ready()
                logger.info("结界突破检测到战斗准备界面，点击「准备」")
                self._human_pause(self.config.action_delay_range)
                try:
                    self._click_on_frame(SceneElement.BTN_BATTLE_PREPARE, screen)
                except TemplateNotExistedError:
                    pass
                battle_started = True
                idle_ticks = 0
                self._sleep(self.config.poll_interval)
                continue

            if not battle_started and self._exists_on_frame(
                SceneElement.OCR_BATTLE_PREPARE, screen, text="准备", is_precise=False
            ):
                self._prepare_before_ready()
                self._human_pause(self.config.action_delay_range)
                try:
                    self._click_on_frame(
                        SceneElement.OCR_BATTLE_PREPARE,
                        screen,
                        text="准备",
                        is_precise=False,
                    )
                except TemplateNotExistedError:
                    pass
                battle_started = True
                idle_ticks = 0
                self._sleep(self.config.poll_interval)
                continue

            cur_auto_roi = (
                self._extract_auto_roi(screen) if self._supports_frame_reuse() else None
            )
            if (
                auto_confirmed
                and auto_roi_ref is not None
                and cur_auto_roi is not None
                and cur_auto_roi.shape == auto_roi_ref.shape
                and float(
                    np.mean(
                        np.abs(
                            cur_auto_roi.astype(np.int16)
                            - auto_roi_ref.astype(np.int16)
                        )
                    )
                )
                < 14.0
            ):
                idle_ticks = 0
                self._sleep(self.config.poll_interval)
                continue

            auto_text = self._get_text_on_frame(SceneElement.OCR_BATTLE_AUTO, screen)
            if auto_text:
                if "自动" in auto_text:
                    battle_started = True
                    auto_confirmed = True
                    manual_streak = 0
                    if cur_auto_roi is not None and float(cur_auto_roi.std()) >= 1.0:
                        auto_roi_ref = cur_auto_roi.copy()
                    idle_ticks = 0
                    self._sleep(self.config.poll_interval)
                    continue
                if "手动" in auto_text:
                    battle_started = True
                    auto_confirmed = False
                    auto_roi_ref = None
                    idle_ticks = 0
                    manual_streak += 1
                    if (
                        self.config.ensure_auto_battle
                        and manual_streak >= 2
                        and auto_toggle_attempts < 3
                    ):
                        self._human_pause(self.config.action_delay_range)
                        try:
                            # 停顿后基于最新实时画面复核并点击，避免开战瞬态「手动」已自动切为「自动」后用旧帧误点切回「手动」
                            self.bot.click_scene_element(
                                SceneElement.OCR_BATTLE_AUTO,
                                text="手动",
                                is_precise=False,
                            )
                            auto_toggle_attempts += 1
                            manual_streak = 0
                            logger.info(
                                "结界突破战斗处于「手动」模式，已点击切换为「自动」(%d/3)",
                                auto_toggle_attempts,
                            )
                        except TemplateNotExistedError:
                            manual_streak = 0
                    self._sleep(self.config.poll_interval)
                    continue
            else:
                auto_roi_ref = None
                manual_streak = 0

            # 若战斗失败界面误弹出「是否再次挑战？」确认框，先点「取消」关闭弹窗再退出
            if self._exists_on_frame(SceneElement.BTN_BATTLE_RETRY_CANCEL, screen):
                logger.info("检测到战斗失败「是否再次挑战？」弹窗，点击「取消」")
                self._human_pause(self.config.action_delay_range)
                try:
                    self._click_on_frame(SceneElement.BTN_BATTLE_RETRY_CANCEL, screen)
                except TemplateNotExistedError:
                    pass
                self._sleep(self.config.poll_interval)
                continue

            idle_ticks += 1
            elapsed = self._now() - start
            if (
                scene == Scene.UNKNOWN
                and idle_ticks >= min_idle
                and (
                    (not battle_started and elapsed >= min(self.config.battle_enter_timeout, 8.0))
                    or (battle_started and idle_ticks >= max(6, min_idle + 4) and idle_ticks % 2 == 0)
                )
                and isinstance(screen, np.ndarray)
                and screen.size > 0
                and hasattr(self.bot, "_find_unknown_exit_button")
                and hasattr(self.bot, "recover_from_unknown_scene")
                and self.bot._find_unknown_exit_button(screen) is not None
            ):
                logger.warning("结界突破战斗期间检测到未知界面退出按钮，自动退出恢复")
                return self.bot.recover_from_unknown_scene()
            if (battle_started and idle_ticks >= min_idle) or (
                not battle_started
                and elapsed >= self.config.battle_enter_timeout
                and idle_ticks >= min_idle
            ):
                self._tap_settlement_area()
            else:
                self._sleep(self.config.poll_interval)

        raise TimeoutError("Realm raid battle exceeded battle_timeout.")

    def _attack_target(self, target: RealmTarget) -> bool:
        """点击目标卡片 -> 等待弹窗「进攻」-> 确认进入战斗，弱网时自动重试。"""
        logger.info("发起结界突破进攻：格子 %s", target.slot)
        attempts = max(1, self.config.action_retries)
        click_point = Point(target.center.x + _CARD_CLICK_OFFSET_X, target.center.y)
        for attempt in range(attempts):
            self.bot.controller.click(click_point, _CARD_CLICK_AREA)
            self._human_pause(self.config.action_delay_range)

            try:
                if hasattr(self.bot, "wait_for_scene_element"):
                    self.bot.wait_for_scene_element(
                        SceneElement.BTN_REALM_ATTACK,
                        timeout=self.config.attack_popup_timeout,
                        interval=self.config.poll_interval,
                    )
                    self._human_pause((0.25, 0.45))
                    self.bot.click_scene_element(SceneElement.BTN_REALM_ATTACK)
                else:
                    self.bot.wait_and_click_scene_element(
                        SceneElement.BTN_REALM_ATTACK,
                        timeout=self.config.attack_popup_timeout,
                        interval=self.config.poll_interval,
                    )
                self._human_pause(self.config.action_delay_range)
            except (TimeoutError, TemplateNotExistedError):
                # 若误点头像弹出了个人主页或刚弹出 3/6/9 胜奖励弹窗，先关掉再重试进攻
                curr_frame = self.bot.capturer.capture()
                dismissed_profile, curr_frame = self._dismiss_player_profile_if_present(
                    curr_frame
                )
                if not dismissed_profile:
                    self._dismiss_milestone_reward_if_present(curr_frame)
                if attempt + 1 < attempts:
                    logger.warning(
                        "等待结界进攻弹窗超时，重试 (%d/%d)",
                        attempt + 1,
                        attempts,
                    )
                    if self.config.retry_delay > 0:
                        self._sleep(self.config.retry_delay)
                continue

            # 等待界面真正离开结界突破进入战斗加载
            deadline = self._now() + max(0.0, self.config.battle_enter_timeout)
            while True:
                scene, _ = self.bot.detect_current_scene()
                if scene != Scene.REALM_RAID:
                    return True
                if self._now() >= deadline:
                    break
                self._sleep(self.config.poll_interval)

            if attempt + 1 < attempts and self.config.retry_delay > 0:
                self._sleep(self.config.retry_delay)

        return False

    def _try_refresh(self) -> bool:
        """尝试点击刷新并确认弹窗（含重试与慢网缓冲）；冷却中返回 False。"""
        attempts = max(1, self.config.action_retries)
        for attempt in range(attempts):
            refresh_text = self.bot.get_current_text_on_scene_element(
                SceneElement.OCR_REALM_REFRESH_TEXT
            )
            if refresh_text and (":" in refresh_text or "：" in refresh_text):
                return False

            try:
                self.bot.click_scene_element(SceneElement.BTN_REALM_REFRESH)
            except TemplateNotExistedError:
                if attempt + 1 < attempts and self.config.retry_delay > 0:
                    self._sleep(self.config.retry_delay)
                continue

            self._human_pause(self.config.action_delay_range)
            if self.config.retry_delay > 0:
                self._sleep(min(self.config.retry_delay, 0.45))

            confirm_center, confirm_area = _REFRESH_CONFIRM_ZONE
            self.bot.controller.click(confirm_center, confirm_area)
            self._human_pause(self.config.action_delay_range)

            # 等待刷新请求返回并重新渲染面板
            scene, _ = self._wait_for_realm_scene()
            if scene == Scene.REALM_RAID:
                return True

        return False

    def _ensure_team_locked(self, screen: np.ndarray) -> np.ndarray:
        """在结界突破界面检查是否已开启固定阵容，若锁处于解锁态则先点击锁定再继续。"""
        if not self.config.ensure_team_locked:
            return screen
        current = screen
        attempts = min(3, max(1, self.config.action_retries))
        for attempt in range(attempts):
            if not self._exists_on_frame(
                SceneElement.ICON_REALM_TEAM_UNLOCKED, current
            ):
                if attempt > 0:
                    logger.info("结界突破已开启固定阵容")
                return current
            logger.info(
                "结界突破检测到未固定阵容，点击开启固定阵容 (%d/%d)",
                attempt + 1,
                attempts,
            )
            try:
                self._click_on_frame(
                    SceneElement.ICON_REALM_TEAM_UNLOCKED, current
                )
            except TemplateNotExistedError:
                return current
            self._human_pause(self.config.action_delay_range)
            if self.config.poll_interval > 0:
                self._sleep(min(self.config.poll_interval, 0.35))
            _, current = self.bot.detect_current_scene()
        if not self._exists_on_frame(
            SceneElement.ICON_REALM_TEAM_UNLOCKED, current
        ):
            logger.info("结界突破已开启固定阵容")
        else:
            logger.warning("多次点击结界突破固定阵容锁图标后仍显示未固定，继续执行")
        return current

    def run(self) -> RealmRaidStats:
        """执行结界突破循环：打完当页 9 个直至自动刷新计为 1 轮；同一玩家最多尝试 max_attempts_per_target 次，打不过即刷新。"""
        stats = RealmRaidStats()
        self.stats = stats
        failed_slots: set[tuple[int, int]] = set()
        attempts_by_slot: dict[tuple[int, int], int] = {}
        retry_slot: Optional[tuple[int, int]] = None
        rounds_done = 0
        max_attempts = max(1, self.config.max_attempts_per_target)
        team_lock_checked = False
        self._preset_team_applied = False
        recovery_count = 0

        if self.config.auto_navigate:
            self._navigate_to_realm_with_retry()

        while True:
            scene, screen = self._wait_for_realm_scene()
            if scene != Scene.REALM_RAID:
                if hasattr(self.bot, "navigate_to") and recovery_count < 3:
                    recovery_count += 1
                    logger.warning(
                        "结界突破意外处于 %s，尝试自动恢复并导航回结界突破 (%d/3)",
                        scene.name,
                        recovery_count,
                    )
                    try:
                        self._navigate_to_realm_with_retry()
                        continue
                    except Exception:
                        pass
                stats.stopped_scene = scene
                stats.stop_reason = RealmRaidStopReason.UNSUPPORTED_SCENE
                return stats

            if (
                self.config.max_rounds > 0
                and rounds_done >= self.config.max_rounds
            ):
                stats.stopped_scene = scene
                stats.stop_reason = RealmRaidStopReason.MAX_ROUNDS_REACHED
                logger.info("结界突破已完成 %d 轮，停止运行", rounds_done)
                return stats

            if (
                self.config.max_battles > 0
                and stats.battles_attempted >= self.config.max_battles
            ):
                stats.stopped_scene = scene
                stats.stop_reason = RealmRaidStopReason.MAX_BATTLES_REACHED
                return stats

            tickets = self._read_tickets(stats, screen=screen)
            if tickets is not None and tickets[0] < self.config.min_tickets:
                stats.stopped_scene = scene
                stats.stop_reason = RealmRaidStopReason.NO_TICKETS
                return stats

            if not team_lock_checked:
                if self.config.preset_team.strip() and self.config.ensure_team_locked:
                    preset_res = apply_battle_preset(
                        self.bot,
                        Scene.REALM_RAID,
                        self.config.preset_team,
                        action_retries=self.config.action_retries,
                        sleep_fn=self._sleep,
                        time_fn=self._now,
                    )
                    raise_if_preset_not_found(preset_res, self.config.preset_team)
                    self._preset_team_applied = True
                    _, screen = self.bot.detect_current_scene()
                screen = self._ensure_team_locked(screen)
                team_lock_checked = True

            targets = self._scan_targets(screen)
            broken_before = sum(1 for t in targets if t.is_broken)
            unbroken_all = [t for t in targets if not t.is_broken]
            available = [
                t
                for t in unbroken_all
                if not self.config.skip_failed_targets or t.slot not in failed_slots
            ]

            if not available:
                rounds_done += 1
                if (
                    self.config.max_rounds > 0
                    and rounds_done >= self.config.max_rounds
                ):
                    stats.stopped_scene = scene
                    stats.stop_reason = RealmRaidStopReason.MAX_ROUNDS_REACHED
                    return stats
                if not self.config.auto_refresh:
                    stats.stopped_scene = scene
                    stats.stop_reason = RealmRaidStopReason.ALL_TARGETS_EXHAUSTED
                    return stats
                if not self._try_refresh():
                    stats.stopped_scene = scene
                    stats.stop_reason = RealmRaidStopReason.REFRESH_ON_COOLDOWN
                    return stats
                stats.refreshes += 1
                failed_slots.clear()
                attempts_by_slot.clear()
                retry_slot = None
                continue

            # 若上一把打某个玩家失败且未达最大重试次数，优先继续打同一个玩家
            chosen = next(
                (t for t in available if t.slot == retry_slot),
                available[0],
            )
            was_last_unbroken = len(unbroken_all) == 1

            if not self._attack_target(chosen):
                failed_slots.add(chosen.slot)
                if retry_slot == chosen.slot:
                    retry_slot = None
                continue

            self._handle_battle()
            stats.battles_attempted += 1

            # 战后等待结界突破面板完全渲染再复检「破」印章
            _, after_screen = self._wait_for_realm_scene()
            after_targets = self._scan_targets(after_screen)
            broken_after = sum(1 for t in after_targets if t.is_broken)
            updated = next(
                (t for t in after_targets if t.slot == chosen.slot), None
            )

            # 打完当页最后一个目标时，游戏会自动刷新为全新 9 格（broken_after 归零）
            auto_refreshed = (
                was_last_unbroken
                and broken_before > 0
                and broken_after == 0
            )
            if auto_refreshed or (updated is not None and updated.is_broken):
                stats.battles_won += 1
                attempts_by_slot.pop(chosen.slot, None)
                if retry_slot == chosen.slot:
                    retry_slot = None
                logger.info(
                    "格子 %s 突破成功（累计胜=%d, 负=%d）",
                    chosen.slot,
                    stats.battles_won,
                    stats.battles_lost,
                )
                if auto_refreshed:
                    rounds_done += 1
                    stats.refreshes += 1
                    failed_slots.clear()
                    attempts_by_slot.clear()
                    logger.info(
                        "当页 9 个结界已全部攻破并触发自动刷新（已完成 %d 轮）",
                        rounds_done,
                    )
            else:
                stats.battles_lost += 1
                tries = attempts_by_slot.get(chosen.slot, 0) + 1
                attempts_by_slot[chosen.slot] = tries
                logger.warning(
                    "格子 %s 突破未破（第 %d/%d 次尝试，累计胜=%d, 负=%d）",
                    chosen.slot,
                    tries,
                    max_attempts,
                    stats.battles_won,
                    stats.battles_lost,
                )
                if tries < max_attempts:
                    # 未达上限，下一把继续打同一个玩家
                    retry_slot = chosen.slot
                else:
                    retry_slot = None
                    if self.config.refresh_on_target_failed:
                        if not self.config.auto_refresh:
                            if self.config.skip_failed_targets:
                                failed_slots.add(chosen.slot)
                            continue
                        logger.warning(
                            "格子 %s 连续 %d 次未打过，尝试主动刷新结界列表",
                            chosen.slot,
                            tries,
                        )
                        if self._try_refresh():
                            stats.refreshes += 1
                            failed_slots.clear()
                            attempts_by_slot.clear()
                        elif self.config.skip_failed_targets:
                            logger.info(
                                "刷新冷却中，先跳过格子 %s，继续挑战当页其余可打结界",
                                chosen.slot,
                            )
                            failed_slots.add(chosen.slot)
                        else:
                            stats.stopped_scene = Scene.REALM_RAID
                            stats.stop_reason = (
                                RealmRaidStopReason.REFRESH_ON_COOLDOWN
                            )
                            return stats
                    elif self.config.skip_failed_targets:
                        failed_slots.add(chosen.slot)
