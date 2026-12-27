"""秘闻副本自动刷取模块（支持从秘闻总览进入或从悬赏封印跳转后直接挑战）。"""

from __future__ import annotations

from dataclasses import dataclass, field
import enum
import math
import random
import re
import time
from typing import Callable, Optional, Sequence

import cv2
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

# 秘闻总览页（Scene.SECRET_ZONE）左侧两列副本卡片列表区域
SECRET_ZONE_LIST_ROI: tuple[int, int, int, int] = (140, 175, 1020, 780)
# 秘闻总览页左上首个槽位（通常为每周轮换的「百战」/「竞速」秘闻）
SECRET_ZONE_TOP_LEFT_SLOT: Point = Point(420, 250)
SECRET_ZONE_LIST_SWIPE_START: Point = Point(560, 680)
SECRET_ZONE_LIST_SWIPE_END: Point = Point(560, 240)

# 秘闻详情页（Scene.SECRET_ZONE_DETAIL）左侧层数列表区域
SECRET_STAGE_LIST_ROI: tuple[int, int, int, int] = (180, 130, 760, 820)
SECRET_STAGE_SWIPE_START: Point = Point(440, 700)
SECRET_STAGE_SWIPE_END: Point = Point(440, 220)
SECRET_STAMINA_OCR_ROI: tuple[int, int, int, int] = (1390, 12, 1525, 62)

# 秘闻详情页顶部标题区域
SECRET_DETAIL_TITLE_ROI: tuple[int, int, int, int] = (650, 65, 950, 135)

# 结算点击安全区
SETTLEMENT_TAP_CENTER: Point = Point(1440, 640)
SETTLEMENT_TAP_SIZE: Size = Size(140, 110)

SECRET_STAGE_NAMES: tuple[str, ...] = (
    "壹",
    "贰",
    "叁",
    "肆",
    "伍",
    "陆",
    "柒",
    "捌",
    "玖",
    "拾",
    "番外",
)

_ARABIC_TO_CN_STAGE: dict[str, str] = {
    "1": "壹",
    "一": "壹",
    "2": "贰",
    "二": "贰",
    "3": "叁",
    "三": "叁",
    "4": "肆",
    "四": "肆",
    "5": "伍",
    "五": "伍",
    "6": "陆",
    "六": "陆",
    "7": "柒",
    "七": "柒",
    "8": "捌",
    "八": "捌",
    "9": "玖",
    "九": "玖",
    "10": "拾",
    "十": "拾",
    "番外": "番外",
}


def normalize_secret_stage(stage: str) -> str:
    """将层数输入统一为秘闻详情页使用的汉字大写（壹~拾/番外），空串表示自动当前选中层。"""
    cleaned = str(stage or "").strip()
    if not cleaned:
        return ""
    cleaned = cleaned.replace("层", "").replace("·", "").strip()
    if cleaned in SECRET_STAGE_NAMES:
        return cleaned
    if cleaned in _ARABIC_TO_CN_STAGE:
        return _ARABIC_TO_CN_STAGE[cleaned]
    for cn in SECRET_STAGE_NAMES:
        if cleaned.startswith(cn):
            return cn
    return cleaned


def parse_secret_stamina(text: str) -> Optional[int]:
    """解析秘闻顶部体力文本（兼容 `1.9万+`、纯数字等）。"""
    cleaned = str(text or "").strip().replace(",", "").replace(" ", "")
    if not cleaned:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*万", cleaned)
    if m:
        try:
            return int(float(m.group(1)) * 10000)
        except ValueError:
            return None
    return parse_int(cleaned)


class SecretZoneStopReason(enum.Enum):
    MAX_BATTLES_REACHED = "max_battles_reached"
    INSUFFICIENT_STAMINA = "insufficient_stamina"
    STAMINA_CONSUMED_LIMIT = "stamina_consumed_limit"
    BATTLE_DEFEAT = "battle_defeat"
    ZONE_NOT_FOUND = "zone_not_found"
    STAGE_NOT_FOUND = "stage_not_found"
    FAILED_TO_ENTER_DETAIL = "failed_to_enter_detail"
    UNSUPPORTED_SCENE = "unsupported_scene"
    INTERRUPTED = "interrupted"


@dataclass(frozen=True)
class SecretZoneConfig:
    """秘闻副本运行配置。

    Attributes:
        zone_name: 目标秘闻名称（如 ``"夏之风物诗"``、``"浪客远道"``）；
            留空时默认点击总览页左上首个秘闻（通常为每周「百战」/「竞速」）。
        stage: 目标层数（``"壹"``~``"拾"`` / ``"番外"``，支持阿拉伯数字）；
            留空时直接挑战当前已高亮选中的层数（悬赏跳转或竞速顺序推进）。
        use_current_selection: 为 True 时直接复用当前秘闻详情页的选中层（适用于悬赏封印跳转）。
        max_battles: 最大战斗次数，``0`` 表示不限制次数。
        min_stamina: 最低保留体力阈值（每次秘闻消耗 3 点体力）。
        max_stamina_consume: 最大允许消耗体力，``None`` 表示不限制。
        stamina_cost_per_battle: 单次战斗消耗体力（秘闻默认 3）。
        stop_on_defeat: 战败后是否立即停止（默认 True，避免秘闻高层反复翻车）。
        preset_team: 战斗准备界面切换的队伍预设（支持 ``"分组/队伍"`` 或 ``"队伍名"``）。
    """

    zone_name: str = ""
    stage: str = ""
    use_current_selection: bool = False
    max_battles: int = 10
    min_stamina: int = 3
    max_stamina_consume: Optional[int] = None
    stamina_cost_per_battle: int = 3
    stop_on_defeat: bool = True
    preset_team: str = ""
    action_retries: int = 3
    scene_wait_timeout: float = 12.0
    battle_timeout: float = 420.0
    poll_interval: float = 0.25
    click_delay_range: tuple[float, float] = (0.35, 0.65)
    settlement_tap_interval: float = 0.40
    max_scroll_attempts: int = 10
    max_consecutive_unknown: int = 20

    @property
    def resolved_stage(self) -> str:
        return normalize_secret_stage(self.stage)


@dataclass
class SecretZoneStats:
    """秘闻副本运行统计结果。"""

    zone_name: str = ""
    stage: str = ""
    battles_completed: int = 0
    battles_lost: int = 0
    stamina_consumed: int = 0
    initial_stamina: Optional[int] = None
    last_stamina: Optional[int] = None
    stop_reason: Optional[SecretZoneStopReason] = None
    stopped_scene: Scene = Scene.UNKNOWN
    detail: str = ""
    notes: list[str] = field(default_factory=list)


def scan_secret_zone_cards(screen: np.ndarray) -> list[tuple[str, Point]]:
    """在秘闻总览页（Scene.SECRET_ZONE）识别当前可见的秘闻名称及点击坐标。"""
    x1, y1, x2, y2 = SECRET_ZONE_LIST_ROI
    crop = screen[y1:y2, x1:x2]
    res = ocr_engine.recognize(crop)
    if not res:
        return []
    cards: list[tuple[str, Point]] = []
    for item in res:
        box = item.box
        label = str(item.text or "").strip()
        if not label or "·" in label or label in ("最新", "制霸", "难度", "排行榜"):
            continue
        xs = [float(p[0]) + x1 for p in box]
        ys = [float(p[1]) + y1 for p in box]
        cx = int(sum(xs) / len(xs))
        cy = int(sum(ys) / len(ys))
        # 秘闻标题位于卡片上半部分（与下方「壹·xxx」区分）
        cards.append((label, Point(cx, cy)))
    return cards


def scan_secret_stages(screen: np.ndarray) -> list[tuple[str, Point, bool]]:
    """在秘闻详情页（Scene.SECRET_ZONE_DETAIL）识别左侧可见层数。

    Returns:
        ``[(stage_prefix, click_point, is_locked), ...]``，其中 ``stage_prefix`` 为 ``壹``~``拾`` 或 ``番外``。
    """
    x1, y1, x2, y2 = SECRET_STAGE_LIST_ROI
    crop = screen[y1:y2, x1:x2]
    res = ocr_engine.recognize(crop)
    if not res:
        return []

    locked_ys: list[int] = []
    raw_stages: list[tuple[str, int, int]] = []
    for item in res:
        box = item.box
        cleaned = str(item.text or "").strip()
        xs = [float(p[0]) + x1 for p in box]
        ys = [float(p[1]) + y1 for p in box]
        cx = int(sum(xs) / len(xs))
        cy = int(sum(ys) / len(ys))
        if "未解锁" in cleaned:
            locked_ys.append(cy)
            continue
        for cn in SECRET_STAGE_NAMES:
            if cleaned.startswith(cn) and ("·" in cleaned or len(cleaned) >= len(cn) + 1):
                raw_stages.append((cn, cx, cy))
                break

    stages: list[tuple[str, Point, bool]] = []
    for cn, cx, cy in raw_stages:
        is_locked = any(0 <= (ly - cy) <= 120 for ly in locked_ys)
        stages.append((cn, Point(cx + 80, cy + 40), is_locked))
    return stages


def _is_secret_stage_highlighted(screen: Optional[np.ndarray], pt: Point) -> Optional[bool]:
    """检测秘闻详情页某层数卡片是否处于金色高亮选中态。"""
    if screen is None or screen.ndim != 3:
        return None
    h, w = screen.shape[:2]
    x1 = max(0, pt.x - 160)
    x2 = min(w, pt.x + 160)
    y1 = max(0, pt.y - 30)
    y2 = min(h, pt.y + 30)
    if x2 <= x1 or y2 <= y1:
        return None
    hsv = cv2.cvtColor(screen[y1:y2, x1:x2], cv2.COLOR_BGR2HSV)
    # 选中态卡片背景呈明亮暖金黄色（H≈18~30, S≈45~140, V>=210）
    gold_mask = (
        (hsv[:, :, 0] >= 15)
        & (hsv[:, :, 0] <= 34)
        & (hsv[:, :, 1] >= 40)
        & (hsv[:, :, 2] >= 200)
    )
    ratio = float(np.mean(gold_mask))
    return ratio >= 0.30


class SecretZoneRunner:
    """秘闻副本自动刷取运行器（支持独立运行与悬赏封印复用）。"""

    def __init__(
        self,
        bot: Bot,
        config: Optional[SecretZoneConfig] = None,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
        time_fn: Callable[[], float] = time.monotonic,
        rng: Optional[random.Random] = None,
        on_battle_prepare: Optional[BattlePrepareHook] = None,
    ) -> None:
        self.bot = bot
        self.config = config or SecretZoneConfig()
        self._sleep = sleep_fn
        self._now = time_fn
        self._rng = rng or random.Random()
        self._on_battle_prepare = on_battle_prepare
        self._preset_team_applied = False
        self.stats: Optional[SecretZoneStats] = None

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

    def _read_stamina(self, screen: Optional[np.ndarray]) -> Optional[int]:
        if screen is None or screen.ndim != 3:
            return None
        x1, y1, x2, y2 = SECRET_STAMINA_OCR_ROI
        h, w = screen.shape[:2]
        if y2 > h or x2 > w:
            return None
        res = ocr_engine.recognize(screen[y1:y2, x1:x2])
        if not res:
            return None
        text = "".join(str(item.text) for item in res)
        return parse_secret_stamina(text)

    def _refresh_resources(
        self,
        stats: SecretZoneStats,
        screen: Optional[np.ndarray],
    ) -> None:
        stamina = self._read_stamina(screen)
        if stamina is not None:
            if stats.initial_stamina is None:
                stats.initial_stamina = stamina
            stats.last_stamina = stamina

    def _compute_stamina_consumed(self, stats: SecretZoneStats) -> int:
        fallback = stats.battles_completed * max(0, self.config.stamina_cost_per_battle)
        if stats.initial_stamina is not None and stats.last_stamina is not None:
            diff = stats.initial_stamina - stats.last_stamina
            if diff >= 0 and diff >= fallback:
                return diff
        return fallback

    def _check_stop_conditions(
        self,
        stats: SecretZoneStats,
        screen: Optional[np.ndarray],
    ) -> Optional[SecretZoneStopReason]:
        self._refresh_resources(stats, screen)
        stats.stamina_consumed = self._compute_stamina_consumed(stats)

        if self.config.max_battles > 0 and stats.battles_completed >= self.config.max_battles:
            return SecretZoneStopReason.MAX_BATTLES_REACHED

        if (
            self.config.max_stamina_consume is not None
            and stats.stamina_consumed >= self.config.max_stamina_consume
        ):
            return SecretZoneStopReason.STAMINA_CONSUMED_LIMIT

        if (
            self.config.min_stamina > 0
            and stats.last_stamina is not None
            and stats.last_stamina < self.config.min_stamina
        ):
            return SecretZoneStopReason.INSUFFICIENT_STAMINA

        return None

    def _enter_detail_from_overview(self, screen: Optional[np.ndarray]) -> bool:
        """从秘闻总览页选择目标秘闻并点击「进入」。"""
        target_zone = self.config.zone_name.strip()
        if not target_zone:
            # 默认选择左上首个秘闻（每周百战/竞速）
            self.bot.controller.click(SECRET_ZONE_TOP_LEFT_SLOT, Size(height=70, width=240))
            self._human_pause(self.config.click_delay_range)
        else:
            found = False
            cur_screen = screen
            for attempt in range(max(1, self.config.max_scroll_attempts)):
                if cur_screen is None:
                    _, cur_screen = self.bot.detect_current_scene()
                for name, pt in scan_secret_zone_cards(cur_screen):
                    if target_zone in name or name in target_zone:
                        self.bot.controller.click(pt, Size(height=44, width=140))
                        self._human_pause(self.config.click_delay_range)
                        found = True
                        break
                if found:
                    break
                if attempt + 1 < self.config.max_scroll_attempts:
                    self.bot.controller.swipe(
                        SECRET_ZONE_LIST_SWIPE_START,
                        SECRET_ZONE_LIST_SWIPE_END,
                        duration_ms=420,
                    )
                    self._sleep(0.55)
                    cur_screen = None
            if not found:
                return False

        for _ in range(max(1, self.config.action_retries)):
            try:
                self.bot.click_scene_element(SceneElement.BTN_SECRET_ZONE_ENTER)
            except TemplateNotExistedError:
                self._sleep(self.config.poll_interval)
                continue
            self._human_pause(self.config.click_delay_range)
            scene, _ = self._wait_for_scenes_with_frame(
                (Scene.SECRET_ZONE_DETAIL,), timeout=4.0
            )
            if scene == Scene.SECRET_ZONE_DETAIL:
                return True
        return False

    def _select_stage(self, screen: Optional[np.ndarray]) -> tuple[bool, Optional[np.ndarray]]:
        """在秘闻详情页选中目标层数（支持上下滚动查找）。"""
        target = self.config.resolved_stage
        if not target or self.config.use_current_selection:
            return True, screen

        cur_screen = screen
        for attempt in range(max(1, self.config.max_scroll_attempts)):
            if cur_screen is None:
                _, cur_screen = self.bot.detect_current_scene()
            for cn, pt, is_locked in scan_secret_stages(cur_screen):
                if cn == target:
                    if is_locked:
                        logger.warning("秘闻目标层数「%s」尚未解锁", target)
                        return False, cur_screen
                    if _is_secret_stage_highlighted(cur_screen, pt) is not True:
                        self.bot.controller.click(pt, Size(height=48, width=180))
                        self._human_pause(self.config.click_delay_range)
                        _, cur_screen = self.bot.detect_current_scene()
                    return True, cur_screen
            if attempt + 1 < self.config.max_scroll_attempts:
                self.bot.controller.swipe(
                    SECRET_STAGE_SWIPE_START,
                    SECRET_STAGE_SWIPE_END,
                    duration_ms=380,
                )
                self._sleep(0.45)
                cur_screen = None
        return False, cur_screen

    def _engage_challenge(self, screen: Optional[np.ndarray]) -> bool:
        for _ in range(max(1, self.config.action_retries)):
            try:
                if screen is not None and hasattr(self.bot, "click_scene_element"):
                    self.bot.click_scene_element(
                        SceneElement.BTN_SECRET_ZONE_CHALLENGE,
                        screen=screen,
                    )
                else:
                    self.bot.click_scene_element(SceneElement.BTN_SECRET_ZONE_CHALLENGE)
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
        """处理秘闻单次战斗（准备 -> 战斗 -> 结算 -> 返回秘闻详情页）。"""
        deadline = self._now() + self.config.battle_timeout
        battle_started = False
        lost = False
        unknown_streak = 0

        while self._now() < deadline:
            scene, screen = self.bot.detect_current_scene()

            if scene == Scene.SECRET_ZONE_DETAIL:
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

            # 战斗结束意外落回其他已识别场景
            if battle_started:
                return scene, lost
            self._sleep(self.config.poll_interval)

        return Scene.UNKNOWN, lost

    def run(self) -> SecretZoneStats:
        """执行秘闻副本自动刷取主循环。"""
        stats = SecretZoneStats(
            zone_name=self.config.zone_name.strip(),
            stage=self.config.resolved_stage,
        )
        self.stats = stats
        self._preset_team_applied = False

        scene, screen = self._wait_for_scenes_with_frame(
            (Scene.SECRET_ZONE, Scene.SECRET_ZONE_DETAIL)
        )
        if (
            scene not in (Scene.SECRET_ZONE, Scene.SECRET_ZONE_DETAIL)
            and not self.config.use_current_selection
            and hasattr(self.bot, "navigate_to")
        ):
            try:
                self.bot.navigate_to(Scene.SECRET_ZONE)
                scene, screen = self._wait_for_scenes_with_frame(
                    (Scene.SECRET_ZONE, Scene.SECRET_ZONE_DETAIL)
                )
            except Exception:
                pass

        if scene == Scene.SECRET_ZONE:
            if not self._enter_detail_from_overview(screen):
                stats.stop_reason = (
                    SecretZoneStopReason.ZONE_NOT_FOUND
                    if self.config.zone_name.strip()
                    else SecretZoneStopReason.FAILED_TO_ENTER_DETAIL
                )
                stats.stopped_scene = scene
                return stats
            scene, screen = self._wait_for_scenes_with_frame((Scene.SECRET_ZONE_DETAIL,))

        if scene != Scene.SECRET_ZONE_DETAIL:
            stats.stop_reason = SecretZoneStopReason.UNSUPPORTED_SCENE
            stats.stopped_scene = scene
            stats.detail = f"unsupported_start_scene:{scene.name}"
            return stats

        ok, screen = self._select_stage(screen)
        if not ok:
            stats.stop_reason = SecretZoneStopReason.STAGE_NOT_FOUND
            stats.stopped_scene = Scene.SECRET_ZONE_DETAIL
            stats.detail = f"stage_not_found:{stats.stage}"
            return stats

        while True:
            stop_reason = self._check_stop_conditions(stats, screen)
            if stop_reason is not None:
                stats.stop_reason = stop_reason
                stats.stopped_scene = Scene.SECRET_ZONE_DETAIL
                return stats

            if not self._engage_challenge(screen):
                stats.stop_reason = SecretZoneStopReason.UNSUPPORTED_SCENE
                stats.stopped_scene = Scene.SECRET_ZONE_DETAIL
                stats.detail = "failed_to_click_challenge"
                return stats

            after_scene, lost = self._handle_battle()
            if lost:
                stats.battles_lost += 1
                if self.config.stop_on_defeat:
                    stats.stop_reason = SecretZoneStopReason.BATTLE_DEFEAT
                    stats.stopped_scene = after_scene
                    return stats
            else:
                stats.battles_completed += 1

            stats.stamina_consumed = self._compute_stamina_consumed(stats)

            if after_scene != Scene.SECRET_ZONE_DETAIL:
                scene, screen = self._wait_for_scenes_with_frame(
                    (Scene.SECRET_ZONE_DETAIL,), timeout=4.0
                )
                if scene != Scene.SECRET_ZONE_DETAIL:
                    stats.stop_reason = (
                        SecretZoneStopReason.MAX_BATTLES_REACHED
                        if (
                            self.config.max_battles > 0
                            and stats.battles_completed >= self.config.max_battles
                        )
                        else SecretZoneStopReason.UNSUPPORTED_SCENE
                    )
                    stats.stopped_scene = scene
                    return stats
            else:
                _, screen = self.bot.detect_current_scene()
