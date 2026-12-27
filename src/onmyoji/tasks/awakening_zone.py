from __future__ import annotations

from dataclasses import dataclass
import enum
import random
import time
from typing import Callable, Optional, Union

import numpy as np

from onmyoji.bot import Bot
from onmyoji.exceptions import TemplateNotExistedError
from onmyoji.logger import get_logger
from onmyoji.mapping import TEMPLATES
from onmyoji.ocr_engine import ocr
from onmyoji.tasks.battle_preset import apply_battle_preset, raise_if_preset_not_found
from onmyoji.tasks.bonus import BonusType
from onmyoji.tasks.exploration import parse_stamina
from onmyoji.types.scene import Scene, SceneElement
from onmyoji.types.types import Point, Size

logger = get_logger(__name__)

# 战斗结算安全拟人点击区（避开中部“再次挑战/提升式神”等按钮）
_SETTLEMENT_ZONES: tuple[tuple[Point, Size], ...] = (
    (Point(1440, 640), Size(140, 110)),
    (Point(800, 845), Size(44, 240)),
    (Point(165, 580), Size(140, 110)),
)

AWAKENING_STAGES: tuple[str, ...] = (
    "壹层",
    "贰层",
    "叁层",
    "肆层",
    "伍层",
    "陆层",
    "柒层",
    "捌层",
    "玖层",
    "拾层",
)

AWAKENING_STAGE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("壹层 (1层)", "壹层"),
    ("贰层 (2层)", "贰层"),
    ("叁层 (3层)", "叁层"),
    ("肆层 (4层)", "肆层"),
    ("伍层 (5层)", "伍层"),
    ("陆层 (6层)", "陆层"),
    ("柒层 (7层)", "柒层"),
    ("捌层 (8层)", "捌层"),
    ("玖层 (9层)", "玖层"),
    ("拾层 (10层)", "拾层"),
)

DEFAULT_AWAKENING_STAMINA_COST = 6


class AwakeningDungeon(enum.Enum):
    """觉醒材料四大麒麟副本。"""

    FIRE = "fire"        # 火麒麟（业火轮）
    WIND = "wind"        # 风麒麟（风转符）
    WATER = "water"      # 水麒麟（水灵鲤）
    THUNDER = "thunder"  # 雷麒麟（天雷鼓）

    @property
    def label(self) -> str:
        return {
            AwakeningDungeon.FIRE: "火麒麟",
            AwakeningDungeon.WIND: "风麒麟",
            AwakeningDungeon.WATER: "水麒麟",
            AwakeningDungeon.THUNDER: "雷麒麟",
        }[self]

    @property
    def default_stage(self) -> str:
        return "拾层"

    @property
    def stages(self) -> tuple[str, ...]:
        return AWAKENING_STAGES

    @property
    def stage_options(self) -> tuple[tuple[str, str], ...]:
        return AWAKENING_STAGE_OPTIONS


# 觉醒之塔总览页 (Scene.AWAKENING_ZONE) 四个麒麟卡片的点击区域（1600x900 实测）
_OVERVIEW_CARD_ZONES: dict[AwakeningDungeon, tuple[Point, Size]] = {
    AwakeningDungeon.FIRE: (Point(265, 420), Size(220, 140)),
    AwakeningDungeon.WIND: (Point(640, 420), Size(220, 140)),
    AwakeningDungeon.WATER: (Point(1015, 420), Size(220, 140)),
    AwakeningDungeon.THUNDER: (Point(1395, 420), Size(220, 140)),
}

# 觉醒材料详情页 (Scene.AWAKENING_ZONE_DETAIL) 左侧四个垂直页签 ROI（x1, y1, x2, y2）
_DETAIL_TAB_ROIS: dict[AwakeningDungeon, tuple[int, int, int, int]] = {
    AwakeningDungeon.FIRE: (28, 115, 86, 285),
    AwakeningDungeon.WIND: (28, 315, 86, 465),
    AwakeningDungeon.WATER: (28, 520, 86, 665),
    AwakeningDungeon.THUNDER: (28, 700, 86, 875),
}

# 左侧层数列表扫描区域（1600x900 实测）
_STAGE_LIST_ROI: tuple[int, int, int, int] = (110, 100, 310, 865)

_DUNGEON_ALIASES: dict[str, AwakeningDungeon] = {
    "fire": AwakeningDungeon.FIRE,
    "huo": AwakeningDungeon.FIRE,
    "火": AwakeningDungeon.FIRE,
    "火麒麟": AwakeningDungeon.FIRE,
    "业火轮": AwakeningDungeon.FIRE,
    "wind": AwakeningDungeon.WIND,
    "feng": AwakeningDungeon.WIND,
    "风": AwakeningDungeon.WIND,
    "风麒麟": AwakeningDungeon.WIND,
    "风转符": AwakeningDungeon.WIND,
    "water": AwakeningDungeon.WATER,
    "shui": AwakeningDungeon.WATER,
    "水": AwakeningDungeon.WATER,
    "水麒麟": AwakeningDungeon.WATER,
    "水灵鲤": AwakeningDungeon.WATER,
    "thunder": AwakeningDungeon.THUNDER,
    "lightning": AwakeningDungeon.THUNDER,
    "lei": AwakeningDungeon.THUNDER,
    "雷": AwakeningDungeon.THUNDER,
    "雷麒麟": AwakeningDungeon.THUNDER,
    "天雷鼓": AwakeningDungeon.THUNDER,
}

_STAGE_ALIASES: dict[str, str] = {
    "1": "壹层",
    "一": "壹层",
    "一层": "壹层",
    "壹": "壹层",
    "2": "贰层",
    "二": "贰层",
    "二层": "贰层",
    "贰": "贰层",
    "3": "叁层",
    "三": "叁层",
    "三层": "叁层",
    "叁": "叁层",
    "4": "肆层",
    "四": "肆层",
    "四层": "肆层",
    "肆": "肆层",
    "5": "伍层",
    "五": "伍层",
    "五层": "伍层",
    "伍": "伍层",
    "6": "陆层",
    "六": "陆层",
    "六层": "陆层",
    "陆": "陆层",
    "7": "柒层",
    "七": "柒层",
    "七层": "柒层",
    "柒": "柒层",
    "8": "捌层",
    "八": "捌层",
    "八层": "捌层",
    "捌": "捌层",
    "9": "玖层",
    "九": "玖层",
    "九层": "玖层",
    "玖": "玖层",
    "10": "拾层",
    "十": "拾层",
    "十层": "拾层",
    "拾": "拾层",
}


def normalize_awakening_dungeon(
    raw: Union[AwakeningDungeon, str],
) -> AwakeningDungeon:
    """将英文代号或中文别名归一化为 AwakeningDungeon 枚举。"""
    if isinstance(raw, AwakeningDungeon):
        return raw
    key = str(raw).strip().lower()
    if key in _DUNGEON_ALIASES:
        return _DUNGEON_ALIASES[key]
    raise ValueError(
        f"Unsupported awakening dungeon: {raw!r} "
        "(valid: 'fire'/火麒麟, 'wind'/风麒麟, 'water'/水麒麟, 'thunder'/雷麒麟)"
    )


def normalize_awakening_stage(raw: Optional[str]) -> str:
    """将层数别名（如 '10'/'十层'/'10层'）归一化为界面标准层数名（壹层~拾层）。"""
    text = (raw or "").strip()
    if not text:
        return "拾层"
    if text in AWAKENING_STAGES:
        return text
    lower = text.lower()
    if lower.endswith("层") and lower[:-1].isdigit():
        lower = lower[:-1]
    if lower in _STAGE_ALIASES:
        return _STAGE_ALIASES[lower]
    if text in _STAGE_ALIASES:
        return _STAGE_ALIASES[text]
    return text


def stamina_cost_for_awakening_stage(_stage: str = "拾层") -> int:
    """返回单人挑战觉醒材料副本的标准体力消耗（固定 6 体力）。"""
    return DEFAULT_AWAKENING_STAMINA_COST


class AwakeningZoneStopReason(enum.Enum):
    """觉醒材料副本任务停止原因。"""

    MAX_BATTLES_REACHED = "max_battles_reached"
    STAMINA_CONSUMED_LIMIT = "stamina_consumed_limit"
    INSUFFICIENT_STAMINA = "insufficient_stamina"
    STAGE_NOT_FOUND = "stage_not_found"
    FAILED_TO_ENTER_DETAIL = "failed_to_enter_detail"
    UNSUPPORTED_SCENE = "unsupported_scene"


@dataclass(frozen=True)
class AwakeningZoneConfig:
    """觉醒材料副本自动化配置。"""

    dungeon: AwakeningDungeon = AwakeningDungeon.FIRE
    stage: str = "拾层"
    max_battles: int = 20
    max_stamina_consume: Optional[int] = None
    min_stamina: int = 6
    check_stamina: bool = True
    ensure_team_locked: bool = True
    ensure_auto_battle: bool = True
    preset_team: str = ""
    bonuses: tuple[BonusType, ...] = ()
    max_stage_scrolls: int = 4

    # --- 弱网容错与拟人节奏 ---
    action_retries: int = 4
    retry_delay: float = 0.45
    scene_wait_timeout: float = 25.0
    unknown_recovery_delay: float = 4.0
    battle_enter_timeout: float = 20.0
    battle_timeout: float = 300.0
    settlement_idle_ticks: int = 2
    poll_interval: float = 0.10
    action_delay_range: tuple[float, float] = (0.35, 0.60)
    settle_delay_range: tuple[float, float] = (0.30, 0.55)

    @property
    def resolved_stage(self) -> str:
        return normalize_awakening_stage(self.stage)

    @property
    def stamina_per_battle(self) -> int:
        return stamina_cost_for_awakening_stage(self.resolved_stage)


@dataclass
class AwakeningZoneStats:
    """觉醒材料副本运行统计与现场状态。"""

    dungeon: AwakeningDungeon = AwakeningDungeon.FIRE
    stage: str = ""
    battles_completed: int = 0
    battles_lost: int = 0
    initial_stamina: Optional[int] = None
    last_stamina: Optional[int] = None
    stamina_consumed: int = 0
    last_materials: Optional[tuple[Optional[int], Optional[int], Optional[int]]] = None
    stopped_scene: Scene = Scene.UNKNOWN
    stop_reason: Optional[AwakeningZoneStopReason] = None
    detail: str = ""


def detect_active_awakening_dungeon(
    screen: np.ndarray,
) -> Optional[AwakeningDungeon]:
    """通过左侧四个垂直页签高亮亮度判断当前选中的麒麟副本（选中态均值约 139，未选中约 93）。"""
    if screen is None or screen.ndim < 2:
        return None
    h, w = screen.shape[:2]
    if h < 880 or w < 90:
        return None
    means: dict[AwakeningDungeon, float] = {}
    for dungeon, (x1, y1, x2, y2) in _DETAIL_TAB_ROIS.items():
        means[dungeon] = float(screen[y1:y2, x1:x2].mean())
    ranked = sorted(means.items(), key=lambda kv: kv[1], reverse=True)
    if (
        len(ranked) == 4
        and (ranked[0][1] - ranked[1][1]) >= 18.0
        and (ranked[1][1] - ranked[-1][1]) <= 15.0
    ):
        return ranked[0][0]
    return None


def _clean_stage_ocr_text(raw: str) -> str:
    """去除层数左侧鸟居图标被 OCR 误识出的前缀杂字符。"""
    text = raw.strip().replace(" ", "")
    for candidate in AWAKENING_STAGES:
        if candidate in text:
            return candidate
    return text.lstrip("FM开TI|1l/")


def scan_visible_awakening_stages(
    screen: np.ndarray,
    *,
    ocr_fn: Optional[Callable[[np.ndarray], list[tuple[str, Point]]]] = None,
) -> list[tuple[str, Point]]:
    """扫描觉醒材料详情页左侧当前可见的所有层数名称及其点击中心坐标。"""
    if screen is None or screen.ndim < 2:
        return []
    if ocr_fn is not None:
        return ocr_fn(screen)
    x1, y1, x2, y2 = _STAGE_LIST_ROI
    h, w = screen.shape[:2]
    if y2 > h or x2 > w:
        return []
    crop = screen[y1:y2, x1:x2]
    res = ocr.recognize(crop)
    if not res:
        return []
    items: list[tuple[str, Point]] = []
    for entry in res:
        cleaned = _clean_stage_ocr_text(entry.text)
        if not cleaned:
            continue
        cx = int(x1 + (entry.box[0][0] + entry.box[2][0]) / 2.0)
        cy = int(y1 + (entry.box[0][1] + entry.box[2][1]) / 2.0)
        items.append((cleaned, Point(cx, cy)))
    return items


class AwakeningZoneRunner:
    """阴阳师觉醒材料副本（火麒麟 / 风麒麟 / 水麒麟 / 雷麒麟）自动化执行器。"""

    def __init__(
        self,
        bot: Bot,
        config: Optional[AwakeningZoneConfig] = None,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
        time_fn: Callable[[], float] = time.monotonic,
        rng: Optional[random.Random] = None,
        stage_scanner: Optional[Callable[[np.ndarray], list[tuple[str, Point]]]] = None,
        dungeon_detector: Optional[
            Callable[[np.ndarray], Optional[AwakeningDungeon]]
        ] = None,
        on_battle_prepare: Optional[Callable[[], None]] = None,
    ) -> None:
        self.bot = bot
        self.config = config or AwakeningZoneConfig()
        self._sleep = sleep_fn
        self._now = time_fn
        self._rng = rng or random.Random()
        self._stage_scanner = stage_scanner
        self._dungeon_detector = dungeon_detector
        self._on_battle_prepare = on_battle_prepare
        self._preset_team_applied: bool = False
        self.stats = AwakeningZoneStats(
            dungeon=self.config.dungeon,
            stage=self.config.resolved_stage,
        )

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

    def _tap_settlement_area(self) -> None:
        center, area = self._rng.choice(_SETTLEMENT_ZONES)
        self.bot.controller.click(center, area)
        self._human_pause(self.config.settle_delay_range)

    def _wait_for_scenes_with_frame(
        self,
        expected: tuple[Scene, ...],
        timeout: Optional[float] = None,
    ) -> tuple[Scene, np.ndarray]:
        limit = self.config.scene_wait_timeout if timeout is None else timeout
        deadline = self._now() + max(0.0, limit)
        unknown_since: Optional[float] = None
        recovered_unknown = False
        scene, screen = self.bot.detect_current_scene()
        while scene not in expected and self._now() < deadline:
            if scene == Scene.BATTLE_DEFEAT:
                unknown_since = None
                if hasattr(self.bot, "dismiss_battle_defeat"):
                    self.bot.dismiss_battle_defeat()
                else:
                    self._tap_settlement_area()
            elif scene != Scene.UNKNOWN:
                return scene, screen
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
                        "觉醒材料副本持续滞留未知场景 %.1fs，尝试通过退出按钮/空白区自动恢复...",
                        now - unknown_since,
                    )
                    self.bot.recover_from_unknown_scene()
                    recovered_unknown = True
                    unknown_since = None
                else:
                    self._sleep(self.config.poll_interval)
            scene, screen = self.bot.detect_current_scene()
        return scene, screen

    def _detect_active_dungeon(
        self, screen: np.ndarray
    ) -> Optional[AwakeningDungeon]:
        if self._dungeon_detector is not None:
            return self._dungeon_detector(screen)
        return detect_active_awakening_dungeon(screen)

    def _scan_stages(self, screen: np.ndarray) -> list[tuple[str, Point]]:
        if self._stage_scanner is not None:
            return self._stage_scanner(screen)
        return scan_visible_awakening_stages(screen)

    def _enter_detail_from_overview(self) -> bool:
        """从觉醒之塔总览页点击目标麒麟卡片进入觉醒材料详情页。"""
        center, area = _OVERVIEW_CARD_ZONES[self.config.dungeon]
        attempts = max(1, self.config.action_retries)
        for attempt in range(attempts):
            logger.info(
                "觉醒之塔点击「%s」卡片 (%d, %d) (%d/%d)",
                self.config.dungeon.label,
                center.x,
                center.y,
                attempt + 1,
                attempts,
            )
            self.bot.controller.click(center, area)
            self._human_pause(self.config.action_delay_range)
            scene, _ = self._wait_for_scenes_with_frame(
                (Scene.AWAKENING_ZONE_DETAIL,),
                timeout=min(self.config.scene_wait_timeout, 8.0),
            )
            if scene == Scene.AWAKENING_ZONE_DETAIL:
                return True
            if attempt + 1 < attempts and self.config.retry_delay > 0:
                self._sleep(self.config.retry_delay)
        return False

    def _ensure_dungeon_tab(self, screen: np.ndarray) -> np.ndarray:
        """确认左侧页签已切换到目标麒麟；若不在目标页签则点击切换。"""
        active = self._detect_active_dungeon(screen)
        if active == self.config.dungeon:
            return screen
        x1, y1, x2, y2 = _DETAIL_TAB_ROIS[self.config.dungeon]
        tab_center = Point((x1 + x2) // 2, (y1 + y2) // 2)
        tab_area = Size(max(20, (y2 - y1) // 2), max(16, (x2 - x1) // 2))
        attempts = max(1, self.config.action_retries)
        current = screen
        for attempt in range(attempts):
            logger.info(
                "切换觉醒材料副本页签至「%s」(%d/%d)",
                self.config.dungeon.label,
                attempt + 1,
                attempts,
            )
            self.bot.controller.click(tab_center, tab_area)
            self._human_pause(self.config.action_delay_range)
            if self.config.poll_interval > 0:
                self._sleep(min(self.config.poll_interval, 0.35))
            _, current = self.bot.detect_current_scene()
            if self._detect_active_dungeon(current) == self.config.dungeon:
                return current
        return current

    @staticmethod
    def _is_stage_highlighted(
        screen: Optional[np.ndarray], pt: Point
    ) -> Optional[bool]:
        """检测左侧层数条是否处于红色笔刷选中高亮态（仅对真实 1600×900 彩色画面生效）。"""
        if screen is None or screen.ndim != 3:
            return None
        h, w = screen.shape[:2]
        if h < 880 or w < 310:
            return None
        y0 = max(0, int(pt.y) - 18)
        y1 = min(h, int(pt.y) + 18)
        if y1 - y0 < 10:
            return None
        patch = screen[y0:y1, 120:260]
        if float(patch.std()) < 1.0:
            return None
        mean_b, mean_g, mean_r = patch.reshape(-1, 3).mean(axis=0)
        return bool((mean_r - mean_g) >= 35.0 and (mean_r - mean_b) >= 45.0)

    def _select_stage(self, screen: np.ndarray) -> tuple[bool, np.ndarray]:
        """在左侧层数列表中定位并点击目标层数（支持上下滑动查找壹层~拾层与选中态校验）。"""
        target = self.config.resolved_stage
        current = screen

        def _find_in_frame(frame: np.ndarray) -> Optional[Point]:
            for name, pt in self._scan_stages(frame):
                if name == target or target in name:
                    return pt
            return None

        pt = _find_in_frame(current)
        scrolled = False
        if pt is None and hasattr(self.bot.controller, "swipe"):
            scrolls = max(0, self.config.max_stage_scrolls)
            for direction in ("down", "up"):
                for _ in range(scrolls):
                    if direction == "down":
                        self.bot.controller.swipe(
                            Point(200, 700), Point(200, 260), duration=0.35
                        )
                    else:
                        self.bot.controller.swipe(
                            Point(200, 260), Point(200, 700), duration=0.35
                        )
                    scrolled = True
                    self._human_pause((0.40, 0.65))
                    _, current = self.bot.detect_current_scene()
                    pt = _find_in_frame(current)
                    if pt is not None:
                        break
                if pt is not None:
                    break

        if pt is None:
            logger.warning(
                "未在「%s」层数列表中找到目标层数「%s」",
                self.config.dungeon.label,
                target,
            )
            return False, current

        if scrolled:
            for _ in range(2):
                self._sleep(0.14)
                _, re_frame = self.bot.detect_current_scene()
                re_pt = _find_in_frame(re_frame)
                if re_pt is None:
                    continue
                dy = abs(re_pt.y - pt.y)
                current, pt = re_frame, re_pt
                if dy <= 6:
                    break

        if self._is_stage_highlighted(current, pt) is True:
            return True, current

        click_attempts = max(1, min(3, self.config.action_retries))
        for attempt in range(click_attempts):
            logger.info(
                "选择觉醒层数「%s·%s」(%d, %d)",
                self.config.dungeon.label,
                target,
                pt.x,
                pt.y,
            )
            self.bot.controller.click(pt, Size(34, 90))
            self._human_pause(self.config.action_delay_range)
            _, current = self.bot.detect_current_scene()
            refreshed_pt = _find_in_frame(current)
            if refreshed_pt is not None:
                pt = refreshed_pt
            highlighted = self._is_stage_highlighted(current, pt)
            if highlighted is not False:
                return True, current
            if attempt + 1 < click_attempts:
                logger.warning(
                    "点击「%s·%s」后未检测到红底选中高亮，重试 (%d/%d)",
                    self.config.dungeon.label,
                    target,
                    attempt + 1,
                    click_attempts,
                )
        return True, current

    def _ensure_team_locked(self, screen: np.ndarray) -> np.ndarray:
        """检查觉醒副本底部「阵容」锁图标，若处于未锁定态则先点击锁定。"""
        if not self.config.ensure_team_locked:
            return screen
        current = screen
        attempts = min(3, max(1, self.config.action_retries))
        for attempt in range(attempts):
            if not self._exists_on_frame(
                SceneElement.ICON_SOUL_TEAM_UNLOCKED, current
            ):
                if attempt > 0:
                    logger.info("觉醒副本已开启固定阵容")
                return current
            logger.info(
                "觉醒副本检测到未固定阵容，点击开启固定阵容 (%d/%d)",
                attempt + 1,
                attempts,
            )
            try:
                self._click_on_frame(
                    SceneElement.ICON_SOUL_TEAM_UNLOCKED, current
                )
            except TemplateNotExistedError:
                return current
            self._human_pause(self.config.action_delay_range)
            if self.config.poll_interval > 0:
                self._sleep(min(self.config.poll_interval, 0.35))
            _, current = self.bot.detect_current_scene()
        if not self._exists_on_frame(
            SceneElement.ICON_SOUL_TEAM_UNLOCKED, current
        ):
            logger.info("觉醒副本已开启固定阵容")
        else:
            logger.warning("多次点击觉醒固定阵容锁图标后仍显示未固定，继续执行")
        return current

    def _refresh_resources(
        self, stats: AwakeningZoneStats, screen: Optional[np.ndarray]
    ) -> None:
        """刷新觉醒材料详情页的体力与高/中/低级觉醒材料余量。"""
        if self.config.check_stamina:
            skip_stamina_ocr = (
                stats.last_stamina is not None and stats.last_stamina >= 10000
            )
            if not skip_stamina_ocr:
                raw_stamina = self._get_text_on_frame(
                    SceneElement.OCR_AWAKENING_STAMINA, screen
                )
                parsed = parse_stamina(raw_stamina)
                if parsed is not None:
                    if stats.initial_stamina is None:
                        stats.initial_stamina = parsed
                    stats.last_stamina = parsed

        def _parse_mat(el: SceneElement) -> Optional[int]:
            raw = self._get_text_on_frame(el, screen)
            if not raw:
                return None
            digits = "".join(ch for ch in raw if ch.isdigit())
            return int(digits) if digits else None

        high = _parse_mat(SceneElement.OCR_AWAKENING_MATERIAL_HIGH)
        mid = _parse_mat(SceneElement.OCR_AWAKENING_MATERIAL_MID)
        low = _parse_mat(SceneElement.OCR_AWAKENING_MATERIAL_LOW)
        if high is not None or mid is not None or low is not None:
            prev = stats.last_materials or (None, None, None)
            stats.last_materials = (
                high if high is not None else prev[0],
                mid if mid is not None else prev[1],
                low if low is not None else prev[2],
            )

    def _compute_stamina_consumed(self, stats: AwakeningZoneStats) -> int:
        by_battles = stats.battles_completed * max(0, self.config.stamina_per_battle)
        if (
            stats.initial_stamina is not None
            and stats.last_stamina is not None
            and stats.initial_stamina < 10000
            and stats.last_stamina < 10000
        ):
            by_ocr = max(0, stats.initial_stamina - stats.last_stamina)
            stats.stamina_consumed = max(by_battles, by_ocr)
        else:
            stats.stamina_consumed = by_battles
        return stats.stamina_consumed

    def _check_stop_conditions(
        self, stats: AwakeningZoneStats, screen: Optional[np.ndarray]
    ) -> Optional[AwakeningZoneStopReason]:
        self._refresh_resources(stats, screen)
        consumed = self._compute_stamina_consumed(stats)

        if (
            self.config.max_battles > 0
            and stats.battles_completed >= self.config.max_battles
        ):
            return AwakeningZoneStopReason.MAX_BATTLES_REACHED

        if (
            self.config.max_stamina_consume is not None
            and self.config.max_stamina_consume > 0
            and consumed >= self.config.max_stamina_consume
        ):
            return AwakeningZoneStopReason.STAMINA_CONSUMED_LIMIT

        if self.config.check_stamina and stats.last_stamina is not None:
            needed = max(self.config.min_stamina, self.config.stamina_per_battle)
            if needed > 0 and stats.last_stamina < needed:
                return AwakeningZoneStopReason.INSUFFICIENT_STAMINA

        return None

    def _engage_challenge(self, screen: Optional[np.ndarray]) -> bool:
        """点击「挑战」按钮并确认离开觉醒材料详情页进入战斗。"""
        attempts = max(1, self.config.action_retries)
        per_try_wait = min(self.config.battle_enter_timeout, 4.0)
        cur_screen = screen

        for attempt in range(attempts):
            try:
                self._click_on_frame(SceneElement.BTN_CHALLENGE, cur_screen)
            except TemplateNotExistedError:
                if attempt + 1 < attempts and self.config.retry_delay > 0:
                    self._sleep(self.config.retry_delay)
                _, cur_screen = self.bot.detect_current_scene()
                continue

            self._human_pause(self.config.action_delay_range)
            deadline = self._now() + max(0.0, per_try_wait)
            while True:
                scene, cur_screen = self.bot.detect_current_scene()
                if scene != Scene.AWAKENING_ZONE_DETAIL:
                    return True
                if self._now() >= deadline:
                    break
                self._sleep(self.config.poll_interval)

            if attempt + 1 < attempts:
                logger.warning(
                    "点击「挑战」后仍停留在觉醒详情页，重试 (%d/%d)",
                    attempt + 1,
                    attempts,
                )
                if self.config.retry_delay > 0:
                    self._sleep(min(self.config.retry_delay, 0.4))

        return False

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
        """未固定阵容进入战斗准备界面时，统一通过准备界面切换预设与加成。"""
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
        if self._on_battle_prepare is not None:
            self._on_battle_prepare()

    def _handle_battle(self) -> tuple[Scene, bool]:
        """接管完整战斗与结算流程，返回 `(返回场景, 是否胜利)`。"""
        start = self._now()
        battle_started = False
        auto_confirmed = False
        auto_roi_ref: Optional[np.ndarray] = None
        manual_streak = 0
        auto_toggle_attempts = 0
        saw_defeat = False
        idle_ticks = 0
        min_idle = max(1, self.config.settlement_idle_ticks)

        while self._now() - start < self.config.battle_timeout:
            scene, screen = self.bot.detect_current_scene()
            if scene in (Scene.AWAKENING_ZONE_DETAIL, Scene.AWAKENING_ZONE):
                self._human_pause(self.config.action_delay_range)
                return scene, not saw_defeat

            if scene == Scene.BATTLE_DEFEAT:
                saw_defeat = True
                if self._exists_on_frame(SceneElement.BTN_BATTLE_RETRY_CANCEL, screen):
                    self._human_pause(self.config.action_delay_range)
                    try:
                        self._click_on_frame(
                            SceneElement.BTN_BATTLE_RETRY_CANCEL, screen
                        )
                    except TemplateNotExistedError:
                        pass
                else:
                    self._tap_settlement_area()
                continue

            if self._exists_on_frame(SceneElement.BTN_BATTLE_PREPARE, screen):
                self._prepare_before_ready()
                logger.info("觉醒战斗准备界面，点击「准备」")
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
                            # 停顿后必须基于最新实时画面复核并点击，避免开战瞬态「手动」已自动切为「自动」后用旧帧误点切回「手动」
                            self.bot.click_scene_element(
                                SceneElement.OCR_BATTLE_AUTO,
                                text="手动",
                                is_precise=False,
                            )
                            auto_toggle_attempts += 1
                            manual_streak = 0
                            logger.info(
                                "觉醒战斗处于「手动」模式，已点击切换为「自动」(%d/3)",
                                auto_toggle_attempts,
                            )
                        except TemplateNotExistedError:
                            manual_streak = 0
                    self._sleep(self.config.poll_interval)
                    continue
            else:
                auto_roi_ref = None
                manual_streak = 0

            idle_ticks += 1
            elapsed = self._now() - start
            if (
                scene == Scene.UNKNOWN
                and idle_ticks >= min_idle
                and (
                    (
                        not battle_started
                        and elapsed >= min(self.config.battle_enter_timeout, 8.0)
                    )
                    or (
                        battle_started
                        and idle_ticks >= max(6, min_idle + 4)
                        and idle_ticks % 2 == 0
                    )
                )
                and isinstance(screen, np.ndarray)
                and screen.size > 0
                and hasattr(self.bot, "_find_unknown_exit_button")
                and hasattr(self.bot, "recover_from_unknown_scene")
                and self.bot._find_unknown_exit_button(screen) is not None
            ):
                logger.warning("觉醒战斗期间检测到未知界面退出按钮，自动退出恢复")
                return self.bot.recover_from_unknown_scene(), not saw_defeat
            if (battle_started and idle_ticks >= min_idle) or (
                not battle_started
                and elapsed >= self.config.battle_enter_timeout
                and idle_ticks >= min_idle
            ):
                self._tap_settlement_area()
            else:
                self._sleep(self.config.poll_interval)

        raise TimeoutError(
            "Awakening zone battle exceeded battle_timeout without returning."
        )

    def run(self) -> AwakeningZoneStats:
        """执行觉醒材料副本自动刷取主循环。"""
        stats = AwakeningZoneStats(
            dungeon=self.config.dungeon,
            stage=self.config.resolved_stage,
        )
        self.stats = stats
        self._preset_team_applied = False
        recovery_count = 0

        scene, screen = self._wait_for_scenes_with_frame(
            (Scene.AWAKENING_ZONE, Scene.AWAKENING_ZONE_DETAIL)
        )
        if (
            scene not in (Scene.AWAKENING_ZONE, Scene.AWAKENING_ZONE_DETAIL)
            and hasattr(self.bot, "navigate_to")
        ):
            recovery_count += 1
            logger.warning(
                "觉醒材料副本启动处于意外场景 %s，尝试自动恢复并导航回觉醒之塔 (%d/3)",
                scene.name,
                recovery_count,
            )
            try:
                self.bot.navigate_to(Scene.AWAKENING_ZONE)
                scene, screen = self._wait_for_scenes_with_frame(
                    (Scene.AWAKENING_ZONE, Scene.AWAKENING_ZONE_DETAIL)
                )
            except Exception:
                pass

        if scene == Scene.AWAKENING_ZONE:
            if not self._enter_detail_from_overview():
                stats.stop_reason = AwakeningZoneStopReason.FAILED_TO_ENTER_DETAIL
                stats.stopped_scene = scene
                return stats
            scene, screen = self._wait_for_scenes_with_frame(
                (Scene.AWAKENING_ZONE_DETAIL,)
            )

        if scene != Scene.AWAKENING_ZONE_DETAIL:
            stats.stop_reason = AwakeningZoneStopReason.UNSUPPORTED_SCENE
            stats.stopped_scene = scene
            stats.detail = f"unsupported_start_scene:{scene.name}"
            return stats

        # 切换到目标麒麟页签 -> 选中目标层数 -> 锁定阵容
        screen = self._ensure_dungeon_tab(screen)
        ok, screen = self._select_stage(screen)
        if not ok:
            stats.stop_reason = AwakeningZoneStopReason.STAGE_NOT_FOUND
            stats.stopped_scene = Scene.AWAKENING_ZONE_DETAIL
            stats.detail = f"stage_not_found:{stats.stage}"
            return stats

        if self.config.preset_team.strip() and self.config.ensure_team_locked:
            preset_res = apply_battle_preset(
                self.bot,
                Scene.AWAKENING_ZONE_DETAIL,
                self.config.preset_team,
                action_retries=self.config.action_retries,
                sleep_fn=self._sleep,
                time_fn=self._now,
            )
            raise_if_preset_not_found(preset_res, self.config.preset_team)
            self._preset_team_applied = True
            _, screen = self.bot.detect_current_scene()
            ok, screen = self._select_stage(screen)
            if not ok:
                stats.stop_reason = AwakeningZoneStopReason.STAGE_NOT_FOUND
                stats.stopped_scene = Scene.AWAKENING_ZONE_DETAIL
                stats.detail = f"stage_not_found:{stats.stage}"
                return stats
        screen = self._ensure_team_locked(screen)

        while True:
            stop_reason = self._check_stop_conditions(stats, screen)
            if stop_reason is not None:
                stats.stop_reason = stop_reason
                stats.stopped_scene = Scene.AWAKENING_ZONE_DETAIL
                logger.info(
                    "觉醒材料副本触发停止条件: %s（%s·%s, 战斗=%d, 消耗体力=%d）",
                    stop_reason.value,
                    stats.dungeon.label,
                    stats.stage,
                    stats.battles_completed,
                    stats.stamina_consumed,
                )
                return stats

            logger.info(
                "开始第 %d 场觉醒材料挑战（%s·%s）",
                stats.battles_completed + 1,
                stats.dungeon.label,
                stats.stage,
            )
            if not self._engage_challenge(screen):
                stats.stop_reason = AwakeningZoneStopReason.UNSUPPORTED_SCENE
                stats.stopped_scene = Scene.AWAKENING_ZONE_DETAIL
                stats.detail = "challenge_click_failed"
                return stats

            end_scene, won = self._handle_battle()
            stats.battles_completed += 1
            if not won:
                stats.battles_lost += 1
            self._compute_stamina_consumed(stats)

            if end_scene == Scene.AWAKENING_ZONE:
                if not self._enter_detail_from_overview():
                    stats.stop_reason = AwakeningZoneStopReason.FAILED_TO_ENTER_DETAIL
                    stats.stopped_scene = end_scene
                    return stats

            scene, screen = self._wait_for_scenes_with_frame(
                (Scene.AWAKENING_ZONE_DETAIL,)
            )
            if scene != Scene.AWAKENING_ZONE_DETAIL:
                if hasattr(self.bot, "navigate_to") and recovery_count < 3:
                    recovery_count += 1
                    logger.warning(
                        "觉醒战斗后意外落入 %s，尝试自动恢复并回到觉醒详情页 (%d/3)",
                        scene.name,
                        recovery_count,
                    )
                    try:
                        self.bot.navigate_to(Scene.AWAKENING_ZONE)
                        if self._enter_detail_from_overview():
                            scene, screen = self._wait_for_scenes_with_frame(
                                (Scene.AWAKENING_ZONE_DETAIL,)
                            )
                            if scene == Scene.AWAKENING_ZONE_DETAIL:
                                screen = self._ensure_dungeon_tab(screen)
                                ok, screen = self._select_stage(screen)
                                if ok:
                                    screen = self._ensure_team_locked(screen)
                                    continue
                    except Exception:
                        pass
                stats.stop_reason = AwakeningZoneStopReason.UNSUPPORTED_SCENE
                stats.stopped_scene = scene
                return stats
