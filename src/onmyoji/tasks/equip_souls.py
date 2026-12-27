"""式神录预设御魂一键装备任务。

支持从庭院、探索副本、结界突破、御魂详情等带「式神录」按钮的场景直接进入式神录，
打开「队伍预设」弹窗，按分组与阵容名称定位目标队伍并一键装备预设御魂，完成后返回原场景。
"""

from __future__ import annotations

from dataclasses import dataclass
import enum
import random
import time
from typing import Callable, Optional, Sequence

import cv2
import numpy as np

from onmyoji.bot import Bot
from onmyoji.exceptions import TargetNotNavigatedError, TemplateNotExistedError
from onmyoji.image import find_image
from onmyoji.logger import get_logger
from onmyoji.mapping import TEMPLATES
from onmyoji.ocr_engine import OcrResult, ocr
from onmyoji.types.scene import Scene, SceneElement
from onmyoji.types.template import Template
from onmyoji.types.types import Point, Size

logger = get_logger("tasks.equip_souls")

# 1600×900 基准坐标系下的「队伍预设」面板区域
GROUP_COLUMN_ROI: tuple[Point, Point] = (Point(1340, 100), Point(1575, 795))
# 仅覆盖队伍卡片标题文字区，避免把右侧排序/详情/装备图标误识为数字噪声
TEAM_LIST_ROI: tuple[Point, Point] = (Point(700, 165), Point(1100, 795))
CONFIRM_DIALOG_ROI: tuple[Point, Point] = (Point(460, 260), Point(1140, 660))
TOAST_ROI: tuple[Point, Point] = (Point(180, 250), Point(1450, 500))

# 一键装备图标在队伍卡片标题栏中的固定 X 坐标兜底值（实测为 1238）
DEFAULT_EQUIP_ICON_X = 1238
EQUIP_ICON_SEARCH_X_RANGE = (1160, 1285)
EQUIP_ICON_Y_HALF_BAND = 40

# 列表滑动起止坐标（DOWN: 向下浏览底部；UP: 向上滑回顶部）
GROUP_SWIPE_START = Point(1455, 650)
GROUP_SWIPE_END = Point(1455, 220)
TEAM_SWIPE_START = Point(960, 680)
TEAM_SWIPE_END = Point(960, 260)

# 各场景直达式神录的按钮映射
DIRECT_SHIKIGAMI_ENTRY: dict[Scene, SceneElement] = {
    Scene.EXPLORATION_STAGE: SceneElement.BTN_EXPLORE_SHIKIGAMI_MINI,
    Scene.SOUL_ZONE_DETAIL: SceneElement.BTN_SOUL_SHIKIGAMI_MINI,
    Scene.REALM_RAID: SceneElement.BTN_REALM_SHIKIGAMI_MINI,
}


class EquipSoulsStopReason(enum.Enum):
    EQUIPPED = "equipped"
    ALREADY_EQUIPPED = "already_equipped"
    PRESET_INCOMPLETE = "preset_incomplete"
    GROUP_NOT_FOUND = "group_not_found"
    TEAM_NOT_FOUND = "team_not_found"
    INVALID_CONFIG = "invalid_config"
    FAILED_TO_OPEN_PRESET = "failed_to_open_preset"


@dataclass(frozen=True)
class EquipSoulsConfig:
    """装备预设御魂任务配置。"""

    team_name: str = ""
    group_name: str = ""
    return_after_equip: bool = True
    max_group_scrolls: int = 4
    max_team_scrolls: int = 6
    action_retries: int = 3
    scene_wait_timeout: float = 15.0
    confirm_popup_timeout: float = 2.5


@dataclass
class EquipSoulsStats:
    """装备预设御魂执行结果统计。"""

    equipped: bool = False
    already_equipped: bool = False
    entry_scene: Scene = Scene.UNKNOWN
    stopped_scene: Scene = Scene.UNKNOWN
    stop_reason: Optional[EquipSoulsStopReason] = None
    matched_group: str = ""
    matched_team: str = ""
    seen_labels: tuple[str, ...] = ()


_PUNCT_CHARS = "·•.,，。:：;；!！?？-_—()（）[]【】'\""


def _normalize_label(text: str) -> str:
    cleaned = "".join(text.strip().lower().split())
    return cleaned.translate(str.maketrans("", "", _PUNCT_CHARS))


def _ocr_box_center(
    box: tuple[tuple, tuple, tuple, tuple], offset: Point
) -> Point:
    xs = [float(pt[0]) for pt in box]
    ys = [float(pt[1]) for pt in box]
    cx = offset.x + (min(xs) + max(xs)) / 2.0
    cy = offset.y + (min(ys) + max(ys)) / 2.0
    return Point(int(round(cx)), int(round(cy)))


def _ocr_roi(
    screen: np.ndarray, roi: tuple[Point, Point]
) -> list[OcrResult]:
    h, w = screen.shape[:2]
    x1 = max(0, min(w, int(roi[0].x)))
    y1 = max(0, min(h, int(roi[0].y)))
    x2 = max(x1 + 1, min(w, int(roi[1].x)))
    y2 = max(y1 + 1, min(h, int(roi[1].y)))
    clip = screen[y1:y2, x1:x2]
    return ocr.recognize(clip) or []


def _match_text_in_ocr_results(
    results: Sequence[OcrResult],
    roi_offset: Point,
    target_text: str,
    *,
    allow_partial: bool = True,
) -> Optional[tuple[Point, str]]:
    norm_target = _normalize_label(target_text)
    if not norm_target or not results:
        return None

    # 1. 精确匹配（忽略大小写、空白与常见标点）
    for item in results:
        if _normalize_label(item.text) == norm_target:
            return _ocr_box_center(item.box, roi_offset), item.text

    if not allow_partial:
        return None

    # 2. 近邻包含匹配（仅容忍 OCR 多识/漏识 1~2 个杂字，防止 '常用' 误匹配 '常用输出' 或 '魂土' 误匹配 '魂土白蛋'）
    best_match: Optional[tuple[int, Point, str]] = None
    for item in results:
        norm_text = _normalize_label(item.text)
        if not norm_text:
            continue
        diff = abs(len(norm_text) - len(norm_target))
        if diff > 2:
            continue
        if norm_target in norm_text or (
            len(norm_text) >= 2 and norm_text in norm_target
        ):
            pt = _ocr_box_center(item.box, roi_offset)
            if best_match is None or diff < best_match[0]:
                best_match = (diff, pt, item.text)
    if best_match is not None:
        return best_match[1], best_match[2]
    return None


def find_text_in_roi(
    screen: np.ndarray,
    roi: tuple[Point, Point],
    target_text: str,
    *,
    allow_partial: bool = True,
) -> Optional[tuple[Point, str]]:
    """在指定 ROI 中通过 OCR 查找目标文本，优先精确匹配，其次严格近邻包含匹配。"""
    if not _normalize_label(target_text):
        return None
    results = _ocr_roi(screen, roi)
    return _match_text_in_ocr_results(
        results, roi[0], target_text, allow_partial=allow_partial
    )


def find_equip_button_for_row(
    screen: np.ndarray,
    row_y: int,
    *,
    threshold: float = 0.78,
) -> Point:
    """在指定队伍卡片标题行 Y 坐标附近定位一键装备预设御魂图标。"""
    h, w = screen.shape[:2]
    y1 = max(0, row_y - EQUIP_ICON_Y_HALF_BAND)
    y2 = min(h, row_y + EQUIP_ICON_Y_HALF_BAND)
    x1 = max(0, min(w - 1, EQUIP_ICON_SEARCH_X_RANGE[0]))
    x2 = max(x1 + 1, min(w, EQUIP_ICON_SEARCH_X_RANGE[1]))

    tmpl_obj = TEMPLATES.get(SceneElement.BTN_PRESET_EQUIP)
    candidates: list[Template] = []
    if isinstance(tmpl_obj, Template):
        candidates.append(tmpl_obj)
    elif isinstance(tmpl_obj, Sequence):
        candidates.extend(t for t in tmpl_obj if isinstance(t, Template))

    band = screen[y1:y2, x1:x2]
    for candidate in candidates:
        if not candidate.path.exists():
            continue
        tmpl = candidate.image
        if (
            band.shape[0] >= tmpl.shape[0]
            and band.shape[1] >= tmpl.shape[1]
        ):
            matched = find_image(band, tmpl, threshold=threshold)
            if matched is not None:
                return Point(int(round(x1 + matched.x)), int(round(y1 + matched.y)))

    return Point(DEFAULT_EQUIP_ICON_X, int(row_y))


def inspect_confirm_dialog(screen: np.ndarray) -> Optional[Point]:
    """检测「即将为全队式神更换预设御魂」确认弹窗，若存在则返回「确定」按钮中心。"""
    results = _ocr_roi(screen, CONFIRM_DIALOG_ROI)
    if not results:
        return None
    full_text = "".join(item.text for item in results)
    has_prompt = (
        "更换" in full_text
        or "预设御魂" in full_text
        or ("取消" in full_text and "确定" in full_text)
    )
    if not has_prompt:
        return None
    for item in results:
        if "确定" in item.text:
            return _ocr_box_center(item.box, CONFIRM_DIALOG_ROI[0])
    return None


def inspect_equip_toast(screen: np.ndarray) -> Optional[EquipSoulsStopReason]:
    """检测点击一键装备后的顶部/中部浮层提示状态。"""
    results = _ocr_roi(screen, TOAST_ROI)
    if not results:
        return None
    full_text = "".join(item.text for item in results)
    if "正在使用预设" in full_text or "已在使用" in full_text:
        return EquipSoulsStopReason.ALREADY_EQUIPPED
    if (
        "完成全队" in full_text
        or "才可以一键装备" in full_text
        or "队伍详情界面" in full_text
    ):
        return EquipSoulsStopReason.PRESET_INCOMPLETE
    if "更换成功" in full_text or "装备成功" in full_text:
        return EquipSoulsStopReason.EQUIPPED
    return None


class EquipSoulsRunner:
    """装备预设御魂任务执行器。"""

    def __init__(
        self,
        bot: Bot,
        config: Optional[EquipSoulsConfig] = None,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.bot = bot
        self.config = config or EquipSoulsConfig()
        self._sleep = sleep_fn
        self.stats = EquipSoulsStats()

    def run(self) -> EquipSoulsStats:
        team_name = self.config.team_name.strip()
        group_name = self.config.group_name.strip()

        if not team_name:
            logger.warning("装备御魂任务未指定目标阵容名称，已跳过")
            self.stats.stop_reason = EquipSoulsStopReason.INVALID_CONFIG
            return self.stats

        scene, screen = self._detect_stable_scene()
        self.stats.entry_scene = scene
        entered_from_outside = scene not in (
            Scene.SHIKIGAMI_RECORDS,
            Scene.SHIKIGAMI_PRESET,
        )

        # 1. 进入式神录并打开「队伍预设」弹窗
        opened = self._open_preset_panel(scene, screen)
        if not opened:
            cur_scene, _ = self.bot.detect_current_scene()
            self.stats.stopped_scene = cur_scene
            self.stats.stop_reason = EquipSoulsStopReason.FAILED_TO_OPEN_PRESET
            return self.stats

        try:
            # 2. 若指定了分组，先切换到对应分组
            if group_name:
                if not self._select_group(group_name):
                    seen_desc = (
                        "、".join(self.stats.seen_labels)
                        if self.stats.seen_labels
                        else "空"
                    )
                    logger.warning(
                        "预设列表中不存在分组「%s」（当前可见分组: %s），已智能结束装备御魂任务",
                        group_name,
                        seen_desc,
                    )
                    self.stats.stop_reason = EquipSoulsStopReason.GROUP_NOT_FOUND
                    return self.stats

            # 3. 查找指定阵容并点击一键装备预设御魂
            reason = self._equip_team(team_name)
            self.stats.stop_reason = reason
            if reason is EquipSoulsStopReason.EQUIPPED:
                self.stats.equipped = True
                logger.info(
                    "已成功装备预设阵容「%s」%s",
                    self.stats.matched_team or team_name,
                    f"（分组：{self.stats.matched_group}）"
                    if self.stats.matched_group
                    else "",
                )
            elif reason is EquipSoulsStopReason.ALREADY_EQUIPPED:
                self.stats.equipped = True
                self.stats.already_equipped = True
                logger.info(
                    "全队已在使用预设阵容「%s」，无需重复更换",
                    self.stats.matched_team or team_name,
                )
            elif reason is EquipSoulsStopReason.PRESET_INCOMPLETE:
                logger.warning(
                    "阵容「%s」尚未完成全队御魂预设，无法一键装备",
                    self.stats.matched_team or team_name,
                )
            elif reason is EquipSoulsStopReason.TEAM_NOT_FOUND:
                group_prefix = (
                    f"分组「{self.stats.matched_group or group_name}」中"
                    if (self.stats.matched_group or group_name)
                    else "当前预设列表中"
                )
                seen_desc = (
                    "、".join(self.stats.seen_labels)
                    if self.stats.seen_labels
                    else "空"
                )
                logger.warning(
                    "%s不存在预设阵容「%s」（当前可见阵容: %s），已智能结束装备御魂任务",
                    group_prefix,
                    team_name,
                    seen_desc,
                )
        finally:
            # 4. 按需关闭预设弹窗并退出式神录返回原场景
            if self.config.return_after_equip:
                self._exit_to_caller(
                    exit_records=entered_from_outside,
                    origin_scene=self.stats.entry_scene,
                )
            cur_scene, _ = self.bot.detect_current_scene()
            self.stats.stopped_scene = cur_scene

        return self.stats

    # ------------------------------------------------------------------
    # 内部流程
    # ------------------------------------------------------------------
    def _detect_stable_scene(self) -> tuple[Scene, np.ndarray]:
        deadline = time.monotonic() + max(1.0, self.config.scene_wait_timeout)
        scene, screen = self.bot.detect_current_scene()
        while scene == Scene.UNKNOWN and time.monotonic() < deadline:
            self._sleep(0.3)
            scene, screen = self.bot.detect_current_scene()
        if scene == Scene.BATTLE_DEFEAT and hasattr(self.bot, "dismiss_battle_defeat"):
            scene = self.bot.dismiss_battle_defeat()
            scene, screen = self.bot.detect_current_scene()
        elif scene == Scene.MAIL:
            try:
                self.bot.click_scene_element(SceneElement.BTN_MAIL_CLOSE, screen=screen)
                self._sleep(0.35)
                scene, screen = self.bot.detect_current_scene()
            except TemplateNotExistedError:
                pass
        return scene, screen

    def _wait_for_scenes(
        self,
        targets: Sequence[Scene],
        timeout: Optional[float] = None,
    ) -> tuple[Scene, np.ndarray]:
        wait_s = self.config.scene_wait_timeout if timeout is None else timeout
        deadline = time.monotonic() + max(0.5, wait_s)
        scene, screen = self.bot.detect_current_scene()
        while scene not in targets and time.monotonic() < deadline:
            self._sleep(0.25)
            scene, screen = self.bot.detect_current_scene()
        return scene, screen

    def _open_preset_panel(self, scene: Scene, screen: np.ndarray) -> bool:
        if scene == Scene.SHIKIGAMI_PRESET:
            return True

        # 先进入式神录
        if scene != Scene.SHIKIGAMI_RECORDS:
            if scene in DIRECT_SHIKIGAMI_ENTRY:
                btn = DIRECT_SHIKIGAMI_ENTRY[scene]
                logger.info("从 %s 点击「式神录」入口进入式神录", scene.name)
                entered = False
                for attempt in range(max(1, self.config.action_retries)):
                    try:
                        self.bot.click_scene_element(
                            btn, screen=screen if attempt == 0 else None
                        )
                        cur, screen = self._wait_for_scenes(
                            (Scene.SHIKIGAMI_RECORDS, Scene.SHIKIGAMI_PRESET),
                            timeout=min(8.0, self.config.scene_wait_timeout),
                        )
                        if cur in (Scene.SHIKIGAMI_RECORDS, Scene.SHIKIGAMI_PRESET):
                            scene = cur
                            entered = True
                            break
                    except TemplateNotExistedError:
                        self._sleep(0.35)
                        scene, screen = self.bot.detect_current_scene()
                        if scene in (Scene.SHIKIGAMI_RECORDS, Scene.SHIKIGAMI_PRESET):
                            entered = True
                            break
                if not entered:
                    logger.warning("直接点击式神录入口未成功，尝试通过导航进入式神录")
                    try:
                        self.bot.navigate_to(Scene.SHIKIGAMI_RECORDS)
                        scene, screen = self.bot.detect_current_scene()
                    except (TargetNotNavigatedError, TimeoutError):
                        return False
            else:
                logger.info("当前位于 %s，导航至式神录", scene.name)
                try:
                    self.bot.navigate_to(Scene.SHIKIGAMI_RECORDS)
                    scene, screen = self.bot.detect_current_scene()
                except (TargetNotNavigatedError, TimeoutError):
                    return False

        if scene == Scene.SHIKIGAMI_PRESET:
            return True

        # 点击「预设」按钮打开队伍预设子窗口
        self._sleep(random.uniform(0.35, 0.60))
        logger.info("在式神录中点击「预设」打开队伍预设窗口")
        for attempt in range(max(1, self.config.action_retries)):
            try:
                self.bot.click_scene_element(
                    SceneElement.LABEL_PRESET,
                    screen=screen if attempt == 0 else None,
                )
            except TemplateNotExistedError:
                self._sleep(0.3)
                scene, screen = self.bot.detect_current_scene()
                if scene == Scene.SHIKIGAMI_PRESET:
                    return True
                continue
            cur, screen = self._wait_for_scenes(
                (Scene.SHIKIGAMI_PRESET,),
                timeout=min(5.0, self.config.scene_wait_timeout),
            )
            if cur == Scene.SHIKIGAMI_PRESET:
                return True
        return False

    def _search_scrollable_list(
        self,
        *,
        roi: tuple[Point, Point],
        target_text: str,
        swipe_down_start: Point,
        swipe_down_end: Point,
        max_scrolls: int,
        swipe_duration: float,
        list_label: str,
    ) -> tuple[Optional[tuple[np.ndarray, Point, str]], tuple[str, ...]]:
        """双向滑动检索预设列表：检测列表触底/无变化时立即停止无效滑动，并记录已见条目。"""
        scroll_limit = max(0, int(max_scrolls))
        seen_ordered: list[str] = []
        seen_norm: set[str] = set()

        def _scan_frame() -> tuple[np.ndarray, Optional[tuple[Point, str]], tuple[str, ...]]:
            frame = self.bot.capturer.capture()
            results = _ocr_roi(frame, roi)
            sig_items: list[str] = []
            for item in results:
                raw = item.text.strip()
                norm = _normalize_label(raw)
                if norm:
                    sig_items.append(norm)
                    if norm not in seen_norm:
                        seen_norm.add(norm)
                        seen_ordered.append(raw)
            found = _match_text_in_ocr_results(results, roi[0], target_text)
            return frame, found, tuple(sig_items)

        # 1. 先检查当前页
        screen, found, prev_sig = _scan_frame()
        if found is not None:
            return (screen, found[0], found[1]), tuple(seen_ordered)
        # 列表为空（该分组没有任何条目）时无需滑动，立即智能结束
        if not prev_sig or scroll_limit <= 0:
            return None, tuple(seen_ordered)

        # 2. 向下滑动，若列表内容不再变化（已触底或不足一页）立即终止下滑
        down_moved = False
        for scroll_idx in range(scroll_limit):
            logger.debug(
                "当前可见%s未匹配「%s」，下滑%s (%d/%d)",
                list_label,
                target_text,
                list_label,
                scroll_idx + 1,
                scroll_limit,
            )
            self.bot.controller.swipe(
                swipe_down_start, swipe_down_end, duration=swipe_duration
            )
            self._sleep(0.35)
            screen, found, cur_sig = _scan_frame()
            if found is not None:
                return (screen, found[0], found[1]), tuple(seen_ordered)
            if cur_sig == prev_sig:
                logger.debug("%s已触底（可见项无变化），停止下滑", list_label)
                break
            down_moved = True
            prev_sig = cur_sig

        # 3. 反向向上滑回顶部区域查找（若已到顶/列表不足一页同样立即停止）
        up_steps = scroll_limit + 2 if down_moved else min(scroll_limit, 2)
        for scroll_idx in range(up_steps):
            logger.debug(
                "向下未找到「%s」，反向回滑%s (%d/%d)",
                target_text,
                list_label,
                scroll_idx + 1,
                up_steps,
            )
            self.bot.controller.swipe(
                swipe_down_end, swipe_down_start, duration=swipe_duration
            )
            self._sleep(0.35)
            screen, found, cur_sig = _scan_frame()
            if found is not None:
                return (screen, found[0], found[1]), tuple(seen_ordered)
            if cur_sig == prev_sig:
                logger.debug("%s已到顶（可见项无变化），停止回滑", list_label)
                break
            prev_sig = cur_sig
        return None, tuple(seen_ordered)

    def _select_group(self, group_name: str) -> bool:
        hit, seen = self._search_scrollable_list(
            roi=GROUP_COLUMN_ROI,
            target_text=group_name,
            swipe_down_start=GROUP_SWIPE_START,
            swipe_down_end=GROUP_SWIPE_END,
            max_scrolls=self.config.max_group_scrolls,
            swipe_duration=0.35,
            list_label="分组",
        )
        self.stats.seen_labels = seen
        if hit is None:
            return False
        _, pt, matched_text = hit
        self.stats.matched_group = matched_text
        logger.info("点击预设分组「%s」@ (%d, %d)", matched_text, pt.x, pt.y)
        # Size 参数顺序为 (height, width)
        self.bot.controller.click(pt, Size(48, 140))
        self._sleep(0.35)
        return True

    def _equip_team(self, team_name: str) -> EquipSoulsStopReason:
        hit, seen = self._search_scrollable_list(
            roi=TEAM_LIST_ROI,
            target_text=team_name,
            swipe_down_start=TEAM_SWIPE_START,
            swipe_down_end=TEAM_SWIPE_END,
            max_scrolls=self.config.max_team_scrolls,
            swipe_duration=0.40,
            list_label="阵容",
        )
        self.stats.seen_labels = seen
        if hit is None:
            return EquipSoulsStopReason.TEAM_NOT_FOUND
        screen, text_pt, matched_text = hit
        self.stats.matched_team = matched_text
        equip_pt = find_equip_button_for_row(screen, int(text_pt.y))
        logger.info(
            "定位预设阵容「%s」，点击一键装备按钮 @ (%d, %d)",
            matched_text,
            equip_pt.x,
            equip_pt.y,
        )
        return self._click_equip_and_confirm(equip_pt)

    def _confirm_equip_dialog(self, initial_pt: Point) -> bool:
        """点击确认弹窗中的「确定」按钮并校验弹窗已关闭，防止动画吞点击或偏移漏点。"""
        confirm_pt: Optional[Point] = initial_pt
        retries = max(1, self.config.action_retries)
        for attempt in range(retries):
            assert confirm_pt is not None
            logger.info(
                "检测到预设御魂更换确认弹窗，点击「确定」@ (%d, %d) (%d/%d)",
                confirm_pt.x,
                confirm_pt.y,
                attempt + 1,
                retries,
            )
            # Size 参数顺序为 (height, width)，确定按钮高约 65px、宽约 215px
            self.bot.controller.click(confirm_pt, Size(40, 130))
            self._sleep(0.45)
            after = self.bot.capturer.capture()
            next_pt = inspect_confirm_dialog(after)
            if next_pt is None:
                return True
            confirm_pt = next_pt
            if attempt + 1 < retries:
                logger.warning(
                    "点击「确定」后确认弹窗仍存在，重试点击 (%d/%d)",
                    attempt + 1,
                    retries,
                )
        return False

    def _click_equip_and_confirm(self, equip_pt: Point) -> EquipSoulsStopReason:
        for attempt in range(max(1, self.config.action_retries)):
            self.bot.controller.click(equip_pt, Size(32, 32))
            self._sleep(random.uniform(0.35, 0.55))
            deadline = time.monotonic() + max(0.6, self.config.confirm_popup_timeout)
            while time.monotonic() < deadline:
                screen = self.bot.capturer.capture()
                confirm_pt = inspect_confirm_dialog(screen)
                if confirm_pt is not None:
                    self._sleep(random.uniform(0.25, 0.45))
                    self._confirm_equip_dialog(confirm_pt)
                    return EquipSoulsStopReason.EQUIPPED

                toast_reason = inspect_equip_toast(screen)
                if toast_reason is not None:
                    return toast_reason

                self._sleep(0.18)

            if attempt + 1 < self.config.action_retries:
                logger.debug(
                    "未检测到确认弹窗或提示，重试点击一键装备 (%d/%d)",
                    attempt + 1,
                    self.config.action_retries,
                )

        # 若多次点击均未出现报错提示也未弹确认框，视作已装备或无变化
        return EquipSoulsStopReason.ALREADY_EQUIPPED

    def _exit_to_caller(
        self,
        *,
        exit_records: bool,
        origin_scene: Scene,
    ) -> None:
        scene, screen = self.bot.detect_current_scene()
        if scene == Scene.SHIKIGAMI_PRESET:
            if not exit_records:
                # 从式神录内启动时，点击「预设」按钮收起预设子窗口并停留在式神录
                logger.debug("收起「队伍预设」子窗口并停留在式神录")
                try:
                    self.bot.click_scene_element(SceneElement.LABEL_PRESET, screen=screen)
                    scene, screen = self._wait_for_scenes(
                        (Scene.SHIKIGAMI_RECORDS,),
                        timeout=5.0,
                    )
                except TemplateNotExistedError:
                    pass
                return

            logger.debug("退出「队伍预设」并返回原场景 %s", origin_scene.name)
            try:
                self.bot.click_scene_element(SceneElement.BTN_RETURN, screen=screen)
                scene, screen = self._wait_for_scenes(
                    (Scene.SHIKIGAMI_RECORDS, origin_scene),
                    timeout=5.0,
                )
                if scene == Scene.SHIKIGAMI_RECORDS:
                    self._sleep(random.uniform(0.35, 0.60))
            except TemplateNotExistedError:
                pass

        if exit_records and scene == Scene.SHIKIGAMI_RECORDS:
            logger.debug("退出式神录返回原场景 %s", origin_scene.name)
            try:
                self.bot.click_scene_element(SceneElement.BTN_RETURN, screen=screen)
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    self._sleep(0.25)
                    cur, _ = self.bot.detect_current_scene()
                    if cur not in (
                        Scene.SHIKIGAMI_RECORDS,
                        Scene.SHIKIGAMI_PRESET,
                        Scene.UNKNOWN,
                    ):
                        break
            except TemplateNotExistedError:
                pass
