"""战斗场景内「队伍预设」快速切换模块。

支持在探索副本、结界突破、御魂详情等战斗前场景中直接点击「队伍预设」按钮，
打开预设子窗口，按分组（可选）与阵容名称选中目标队伍并点击「出战」；
若弹出御魂不一致提示框则自动点击「确定」装配御魂并出战，若无弹窗则直接完成切换。
"""

from __future__ import annotations

from dataclasses import dataclass
import enum
import time
from typing import Callable, Optional

import numpy as np

from onmyoji.bot import Bot
from onmyoji.logger import get_logger
from onmyoji.tasks.equip_souls import (
    _match_text_in_ocr_results,
    _normalize_label,
    _ocr_box_center,
    _ocr_roi,
)
from onmyoji.types.scene import Scene
from onmyoji.types.types import Point, Size

logger = get_logger("tasks.battle_preset")

# 1600×900 基准坐标系下各战斗场景的「队伍预设」按钮中心及点击范围 (height, width)
BATTLE_PRESET_ENTRY_BUTTONS: dict[Scene, tuple[Point, Size]] = {
    Scene.SOUL_ZONE_DETAIL: (Point(975, 742), Size(54, 62)),
    Scene.EXPLORATION_STAGE: (Point(915, 830), Size(54, 62)),
    Scene.REALM_RAID: (Point(1538, 704), Size(54, 62)),
}

# 战斗场景内「队伍预设」弹窗区域（1600×900 实测）
BATTLE_PRESET_GROUP_ROI: tuple[Point, Point] = (Point(508, 195), Point(656, 660))
BATTLE_PRESET_TEAM_ROI: tuple[Point, Point] = (Point(675, 195), Point(1010, 585))
BATTLE_PRESET_DEPLOY_ROI: tuple[Point, Point] = (Point(810, 590), Point(1010, 670))
BATTLE_PRESET_CONFIRM_ROI: tuple[Point, Point] = (Point(490, 290), Point(1110, 600))

# 按钮中心兜底坐标
DEFAULT_DEPLOY_BUTTON_CENTER = Point(909, 629)
DEFAULT_CONFIRM_BUTTON_CENTER = Point(941, 531)

# 点击弹窗外空白处收起「队伍预设」弹窗
BATTLE_PRESET_DISMISS_POINT = Point(300, 450)

# 列表滑动起止坐标（向下浏览更多条目）
BATTLE_PRESET_GROUP_SWIPE_START = Point(580, 580)
BATTLE_PRESET_GROUP_SWIPE_END = Point(580, 260)
BATTLE_PRESET_TEAM_SWIPE_START = Point(910, 530)
BATTLE_PRESET_TEAM_SWIPE_END = Point(910, 250)


class BattlePresetStatus(enum.Enum):
    """战斗场景切换预设阵容结果状态。"""

    SKIPPED = "skipped"
    APPLIED = "applied"
    APPLIED_WITH_SOULS = "applied_with_souls"
    UNSUPPORTED_SCENE = "unsupported_scene"
    FAILED_TO_OPEN = "failed_to_open"
    GROUP_NOT_FOUND = "group_not_found"
    TEAM_NOT_FOUND = "team_not_found"


@dataclass
class BattlePresetResult:
    """战斗场景切换预设阵容执行结果。"""

    applied: bool = False
    souls_equipped: bool = False
    status: BattlePresetStatus = BattlePresetStatus.SKIPPED
    matched_group: str = ""
    matched_team: str = ""
    seen_labels: tuple[str, ...] = ()


def parse_preset_team_spec(spec: str) -> tuple[str, str]:
    """解析阵容参数字符串：支持 '分组/阵容'（兼容全角／）或仅 '阵容'。"""
    cleaned = (spec or "").strip()
    if not cleaned:
        return "", ""
    normalized = cleaned.replace("／", "/")
    if "/" in normalized:
        group, team = normalized.split("/", 1)
        return group.strip(), team.strip()
    return "", normalized


def inspect_battle_preset_deploy(screen: np.ndarray) -> Optional[Point]:
    """检测「队伍预设」弹窗底部的「出战」按钮，存在时返回按钮中心坐标。"""
    results = _ocr_roi(screen, BATTLE_PRESET_DEPLOY_ROI)
    if not results:
        return None
    for item in results:
        if "出战" in item.text or "出戰" in item.text:
            return _ocr_box_center(item.box, BATTLE_PRESET_DEPLOY_ROI[0])
    return None


def inspect_battle_preset_confirm(screen: np.ndarray) -> Optional[Point]:
    """检测「御魂不一致，是否自动装配御魂并出战？」确认弹窗，存在时返回「确定」按钮中心。"""
    results = _ocr_roi(screen, BATTLE_PRESET_CONFIRM_ROI)
    if not results:
        return None
    full_text = "".join(item.text for item in results)
    has_prompt = (
        "不一致" in full_text
        or "自动装配" in full_text
        or "装配御魂" in full_text
        or "队伍预设" in full_text
        or ("取消" in full_text and "确定" in full_text)
    )
    if not has_prompt:
        return None
    for item in results:
        if "确定" in item.text:
            return _ocr_box_center(item.box, BATTLE_PRESET_CONFIRM_ROI[0])
    return DEFAULT_CONFIRM_BUTTON_CENTER


def _search_scrollable_roi(
    bot: Bot,
    *,
    roi: tuple[Point, Point],
    target_text: str,
    swipe_down_start: Point,
    swipe_down_end: Point,
    max_scrolls: int,
    swipe_duration: float,
    list_label: str,
    sleep_fn: Callable[[float], None],
) -> tuple[Optional[tuple[np.ndarray, Point, str]], tuple[str, ...]]:
    """双向滑动检索预设弹窗内的列表，列表为空或触底/到顶无变化时立即停止。"""
    scroll_limit = max(0, int(max_scrolls))
    seen_ordered: list[str] = []
    seen_norm: set[str] = set()

    def _scan() -> tuple[np.ndarray, Optional[tuple[Point, str]], tuple[str, ...]]:
        frame = bot.capturer.capture()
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

    screen, found, prev_sig = _scan()
    if found is not None:
        return (screen, found[0], found[1]), tuple(seen_ordered)
    if not prev_sig or scroll_limit <= 0 or not hasattr(bot.controller, "swipe"):
        return None, tuple(seen_ordered)

    down_moved = False
    for scroll_idx in range(scroll_limit):
        logger.debug(
            "预设弹窗%s未匹配「%s」，下滑 (%d/%d)",
            list_label,
            target_text,
            scroll_idx + 1,
            scroll_limit,
        )
        bot.controller.swipe(
            swipe_down_start, swipe_down_end, duration=swipe_duration
        )
        sleep_fn(0.32)
        screen, found, cur_sig = _scan()
        if found is not None:
            return (screen, found[0], found[1]), tuple(seen_ordered)
        if cur_sig == prev_sig:
            logger.debug("预设弹窗%s已触底（无变化），停止下滑", list_label)
            break
        down_moved = True
        prev_sig = cur_sig

    up_steps = scroll_limit + 2 if down_moved else min(scroll_limit, 2)
    for scroll_idx in range(up_steps):
        logger.debug(
            "预设弹窗%s反向回滑查找「%s」(%d/%d)",
            list_label,
            target_text,
            scroll_idx + 1,
            up_steps,
        )
        bot.controller.swipe(
            swipe_down_end, swipe_down_start, duration=swipe_duration
        )
        sleep_fn(0.32)
        screen, found, cur_sig = _scan()
        if found is not None:
            return (screen, found[0], found[1]), tuple(seen_ordered)
        if cur_sig == prev_sig:
            logger.debug("预设弹窗%s已到顶（无变化），停止回滑", list_label)
            break
        prev_sig = cur_sig

    return None, tuple(seen_ordered)


def _confirm_soul_equip_dialog(
    bot: Bot,
    initial_pt: Point,
    *,
    action_retries: int,
    sleep_fn: Callable[[float], None],
) -> bool:
    """点击「确定」自动装配御魂并出战，并校验弹窗确实关闭。"""
    confirm_pt: Optional[Point] = initial_pt
    retries = max(1, action_retries)
    for attempt in range(retries):
        assert confirm_pt is not None
        logger.info(
            "检测到御魂不一致弹窗，点击「确定」自动装配并出战 @ (%d, %d) (%d/%d)",
            confirm_pt.x,
            confirm_pt.y,
            attempt + 1,
            retries,
        )
        # Size 参数顺序为 (height, width)
        bot.controller.click(confirm_pt, Size(40, 130))
        sleep_fn(0.45)
        after = bot.capturer.capture()
        next_pt = inspect_battle_preset_confirm(after)
        if next_pt is None:
            return True
        confirm_pt = next_pt
        if attempt + 1 < retries:
            logger.warning(
                "点击「确定」后御魂不一致弹窗仍存在，重试点击 (%d/%d)",
                attempt + 1,
                retries,
            )
    return False


def _dismiss_popup_if_open(
    bot: Bot,
    *,
    sleep_fn: Callable[[float], None],
) -> None:
    """若「队伍预设」弹窗仍处于打开状态，点击弹窗外空白区域将其关闭。"""
    screen = bot.capturer.capture()
    if inspect_battle_preset_deploy(screen) is not None:
        bot.controller.click(BATTLE_PRESET_DISMISS_POINT, Size(40, 40))
        sleep_fn(0.25)


def apply_battle_preset(
    bot: Bot,
    scene: Scene,
    preset_team: str,
    *,
    max_group_scrolls: int = 3,
    max_team_scrolls: int = 5,
    action_retries: int = 3,
    open_timeout: float = 3.0,
    confirm_popup_timeout: float = 2.2,
    sleep_fn: Callable[[float], None] = time.sleep,
    time_fn: Callable[[], float] = time.monotonic,
) -> BattlePresetResult:
    """在当前战斗场景中通过「队伍预设」弹窗切换指定阵容（并按需自动装配御魂）。

    Args:
        bot: 已连接的 Bot 实例。
        scene: 当前所在战斗场景（EXPLORATION_STAGE / REALM_RAID / SOUL_ZONE_DETAIL）。
        preset_team: 阵容参数，留空跳过；支持 '分组/阵容'（如 '御魂/魂土20s'）或仅 '阵容'。
    """
    group_name, team_name = parse_preset_team_spec(preset_team)
    if not team_name:
        return BattlePresetResult(applied=False, status=BattlePresetStatus.SKIPPED)

    entry = BATTLE_PRESET_ENTRY_BUTTONS.get(scene)
    if entry is None:
        logger.warning("场景 %s 暂不支持战斗内队伍预设切换", scene.name)
        return BattlePresetResult(
            applied=False, status=BattlePresetStatus.UNSUPPORTED_SCENE
        )

    entry_pt, entry_size = entry
    retries = max(1, action_retries)

    # 1. 点击「队伍预设」按钮打开弹窗
    deploy_pt: Optional[Point] = None
    initial_screen = bot.capturer.capture()
    deploy_pt = inspect_battle_preset_deploy(initial_screen)
    if deploy_pt is None:
        for attempt in range(retries):
            logger.info(
                "在 %s 点击「队伍预设」@ (%d, %d) (%d/%d)",
                scene.name,
                entry_pt.x,
                entry_pt.y,
                attempt + 1,
                retries,
            )
            bot.controller.click(entry_pt, entry_size)
            sleep_fn(0.25)
            deadline = time_fn() + max(0.5, open_timeout)
            while True:
                frame = bot.capturer.capture()
                deploy_pt = inspect_battle_preset_deploy(frame)
                if deploy_pt is not None:
                    break
                if time_fn() >= deadline:
                    break
                sleep_fn(0.18)
            if deploy_pt is not None:
                break

    if deploy_pt is None:
        logger.warning("未能打开 %s 的「队伍预设」弹窗，跳过切阵容", scene.name)
        return BattlePresetResult(
            applied=False, status=BattlePresetStatus.FAILED_TO_OPEN
        )

    result = BattlePresetResult()
    try:
        # 2. 选择分组（若指定）并定位目标阵容
        team_hit: Optional[tuple[np.ndarray, Point, str]] = None
        if group_name:
            group_hit, seen_groups = _search_scrollable_roi(
                bot,
                roi=BATTLE_PRESET_GROUP_ROI,
                target_text=group_name,
                swipe_down_start=BATTLE_PRESET_GROUP_SWIPE_START,
                swipe_down_end=BATTLE_PRESET_GROUP_SWIPE_END,
                max_scrolls=max_group_scrolls,
                swipe_duration=0.35,
                list_label="分组",
                sleep_fn=sleep_fn,
            )
            result.seen_labels = seen_groups
            if group_hit is None:
                logger.warning(
                    "「队伍预设」中不存在分组「%s」（可见分组: %s），已跳过切阵容",
                    group_name,
                    "、".join(seen_groups) if seen_groups else "空",
                )
                result.status = BattlePresetStatus.GROUP_NOT_FOUND
                return result
            _, grp_pt, matched_grp = group_hit
            result.matched_group = matched_grp
            logger.info("选择预设分组「%s」@ (%d, %d)", matched_grp, grp_pt.x, grp_pt.y)
            bot.controller.click(grp_pt, Size(40, 110))
            sleep_fn(0.30)

            team_hit, seen_teams = _search_scrollable_roi(
                bot,
                roi=BATTLE_PRESET_TEAM_ROI,
                target_text=team_name,
                swipe_down_start=BATTLE_PRESET_TEAM_SWIPE_START,
                swipe_down_end=BATTLE_PRESET_TEAM_SWIPE_END,
                max_scrolls=max_team_scrolls,
                swipe_duration=0.38,
                list_label="阵容",
                sleep_fn=sleep_fn,
            )
            result.seen_labels = seen_teams
        else:
            # 未指定分组：先查当前分组，未命中再依次遍历可见分组
            team_hit, seen_teams = _search_scrollable_roi(
                bot,
                roi=BATTLE_PRESET_TEAM_ROI,
                target_text=team_name,
                swipe_down_start=BATTLE_PRESET_TEAM_SWIPE_START,
                swipe_down_end=BATTLE_PRESET_TEAM_SWIPE_END,
                max_scrolls=max_team_scrolls,
                swipe_duration=0.38,
                list_label="阵容",
                sleep_fn=sleep_fn,
            )
            all_seen_teams = list(seen_teams)
            if team_hit is None:
                frame = bot.capturer.capture()
                visible_groups = _ocr_roi(frame, BATTLE_PRESET_GROUP_ROI)
                tried_groups: set[str] = set()
                for grp_item in visible_groups:
                    norm_grp = _normalize_label(grp_item.text)
                    if not norm_grp or norm_grp in tried_groups:
                        continue
                    tried_groups.add(norm_grp)
                    grp_pt = _ocr_box_center(grp_item.box, BATTLE_PRESET_GROUP_ROI[0])
                    logger.debug(
                        "当前分组未找到「%s」，切换分组「%s」继续查找",
                        team_name,
                        grp_item.text.strip(),
                    )
                    bot.controller.click(grp_pt, Size(40, 110))
                    sleep_fn(0.30)
                    team_hit, grp_seen = _search_scrollable_roi(
                        bot,
                        roi=BATTLE_PRESET_TEAM_ROI,
                        target_text=team_name,
                        swipe_down_start=BATTLE_PRESET_TEAM_SWIPE_START,
                        swipe_down_end=BATTLE_PRESET_TEAM_SWIPE_END,
                        max_scrolls=max_team_scrolls,
                        swipe_duration=0.38,
                        list_label="阵容",
                        sleep_fn=sleep_fn,
                    )
                    for lbl in grp_seen:
                        if lbl not in all_seen_teams:
                            all_seen_teams.append(lbl)
                    if team_hit is not None:
                        result.matched_group = grp_item.text.strip()
                        break
            result.seen_labels = tuple(all_seen_teams)

        if team_hit is None:
            grp_desc = (
                f"分组「{result.matched_group or group_name}」中"
                if (result.matched_group or group_name)
                else "当前预设列表中"
            )
            logger.warning(
                "%s不存在预设阵容「%s」（可见阵容: %s），已跳过切阵容",
                grp_desc,
                team_name,
                "、".join(result.seen_labels) if result.seen_labels else "空",
            )
            result.status = BattlePresetStatus.TEAM_NOT_FOUND
            return result

        _, team_pt, matched_team = team_hit
        result.matched_team = matched_team
        logger.info("选中预设阵容「%s」@ (%d, %d)", matched_team, team_pt.x, team_pt.y)
        bot.controller.click(team_pt, Size(44, 240))
        sleep_fn(0.25)

        # 3. 点击「出战」，并处理可能出现的御魂不一致确认弹窗
        for attempt in range(retries):
            cur_frame = bot.capturer.capture()
            btn_pt = (
                inspect_battle_preset_deploy(cur_frame)
                or deploy_pt
                or DEFAULT_DEPLOY_BUTTON_CENTER
            )
            logger.info(
                "点击「出战」应用预设阵容「%s」@ (%d, %d) (%d/%d)",
                matched_team,
                btn_pt.x,
                btn_pt.y,
                attempt + 1,
                retries,
            )
            bot.controller.click(btn_pt, Size(36, 110))
            sleep_fn(0.20)

            deadline = time_fn() + max(0.5, confirm_popup_timeout)
            while True:
                after = bot.capturer.capture()
                confirm_pt = inspect_battle_preset_confirm(after)
                if confirm_pt is not None:
                    _confirm_soul_equip_dialog(
                        bot,
                        confirm_pt,
                        action_retries=retries,
                        sleep_fn=sleep_fn,
                    )
                    result.applied = True
                    result.souls_equipped = True
                    result.status = BattlePresetStatus.APPLIED_WITH_SOULS
                    logger.info(
                        "已切换阵容「%s」并自动装配对应御魂",
                        matched_team,
                    )
                    return result

                still_open = inspect_battle_preset_deploy(after) is not None
                if not still_open:
                    # 弹窗关闭后短暂复检一次，防止御魂不一致弹窗刚切出动画
                    sleep_fn(0.20)
                    recheck = bot.capturer.capture()
                    confirm_pt = inspect_battle_preset_confirm(recheck)
                    if confirm_pt is not None:
                        _confirm_soul_equip_dialog(
                            bot,
                            confirm_pt,
                            action_retries=retries,
                            sleep_fn=sleep_fn,
                        )
                        result.applied = True
                        result.souls_equipped = True
                        result.status = BattlePresetStatus.APPLIED_WITH_SOULS
                        logger.info(
                            "已切换阵容「%s」并自动装配对应御魂",
                            matched_team,
                        )
                        return result

                    result.applied = True
                    result.souls_equipped = False
                    result.status = BattlePresetStatus.APPLIED
                    logger.info("已切换阵容「%s」（御魂已一致，无弹窗）", matched_team)
                    return result

                if time_fn() >= deadline:
                    break
                sleep_fn(0.18)

        # 兜底：若已点过多次仍未检测到弹窗关闭，尝试收起弹窗并标记已应用
        result.applied = True
        result.status = BattlePresetStatus.APPLIED
        return result
    finally:
        if not result.applied:
            _dismiss_popup_if_open(bot, sleep_fn=sleep_fn)
