"""战斗场景内「队伍预设」快速切换模块。

支持在探索副本、结界突破、御魂详情等战斗前场景中直接点击「队伍预设」按钮，
打开预设子窗口，按分组（可选）与阵容名称选中目标队伍并点击「出战」（探索场景
无底部出战栏时则直接选中并收起弹窗）；若弹出御魂不一致提示框则自动点击「确定」
装配御魂并出战，若无弹窗则直接完成切换。
"""

from __future__ import annotations

from dataclasses import dataclass
import enum
import random
import time
from typing import Callable, Optional

import numpy as np

from onmyoji.bot import Bot
from onmyoji.logger import get_logger
from onmyoji.tasks.equip_souls import (
    EquipSoulsStopReason,
    _match_text_in_ocr_results,
    _normalize_label,
    _ocr_box_center,
    _ocr_roi,
    inspect_equip_toast,
)
from onmyoji.types.scene import Scene
from onmyoji.types.types import Point, Size

logger = get_logger("tasks.battle_preset")


@dataclass(frozen=True)
class BattlePresetLayout:
    """单个战斗场景下「队伍预设」入口按钮与弹窗坐标布局（1600×900 实测）。"""

    entry_center: Point
    entry_size: Size
    popup_roi: tuple[Point, Point]
    group_roi: tuple[Point, Point]
    team_roi: tuple[Point, Point]
    deploy_roi: tuple[Point, Point]
    default_deploy_center: Point
    group_swipe_start: Point
    group_swipe_end: Point
    team_swipe_start: Point
    team_swipe_end: Point
    dismiss_point: Point
    has_deploy_button: bool = True
    equip_icon_x: Optional[int] = None


_SOUL_ZONE_PRESET_LAYOUT = BattlePresetLayout(
    entry_center=Point(975, 742),
    entry_size=Size(54, 62),
    popup_roi=(Point(500, 190), Point(1165, 675)),
    group_roi=(Point(508, 195), Point(656, 660)),
    team_roi=(Point(675, 195), Point(1080, 585)),
    deploy_roi=(Point(810, 590), Point(1010, 670)),
    default_deploy_center=Point(909, 629),
    group_swipe_start=Point(580, 580),
    group_swipe_end=Point(580, 260),
    team_swipe_start=Point(910, 530),
    team_swipe_end=Point(910, 250),
    dismiss_point=Point(420, 450),
    has_deploy_button=True,
    equip_icon_x=1109,
)

# 各战斗场景实测弹窗布局（1600×900 基准坐标系）
# 注意：不同战斗场景的「队伍预设」弹窗锚点不同，不能共用同一套 ROI。
BATTLE_PRESET_LAYOUTS: dict[Scene, BattlePresetLayout] = {
    Scene.SOUL_ZONE_DETAIL: _SOUL_ZONE_PRESET_LAYOUT,
    Scene.AWAKENING_ZONE_DETAIL: _SOUL_ZONE_PRESET_LAYOUT,
    Scene.SHIKIGAMI_CHALLENGE: _SOUL_ZONE_PRESET_LAYOUT,
    Scene.REALM_RAID: BattlePresetLayout(
        entry_center=Point(1538, 704),
        entry_size=Size(54, 62),
        popup_roi=(Point(785, 215), Point(1450, 695)),
        group_roi=(Point(792, 220), Point(940, 688)),
        team_roi=(Point(955, 220), Point(1360, 622)),
        deploy_roi=(Point(1090, 622), Point(1295, 692)),
        default_deploy_center=Point(1191, 657),
        group_swipe_start=Point(865, 600),
        group_swipe_end=Point(865, 280),
        team_swipe_start=Point(1160, 560),
        team_swipe_end=Point(1160, 280),
        dismiss_point=Point(300, 450),
        has_deploy_button=True,
        equip_icon_x=1390,
    ),
    Scene.EXPLORATION_STAGE: BattlePresetLayout(
        entry_center=Point(915, 830),
        entry_size=Size(54, 62),
        popup_roi=(Point(445, 280), Point(1110, 765)),
        group_roi=(Point(452, 285), Point(600, 752)),
        team_roi=(Point(615, 285), Point(940, 750)),
        deploy_roi=(Point(750, 680), Point(955, 760)),
        default_deploy_center=Point(851, 723),
        group_swipe_start=Point(525, 670),
        group_swipe_end=Point(525, 350),
        team_swipe_start=Point(820, 650),
        team_swipe_end=Point(820, 350),
        dismiss_point=Point(250, 450),
        has_deploy_button=False,
        equip_icon_x=1051,
    ),
    Scene.BATTLE_PREPARE: BattlePresetLayout(
        entry_center=Point(76, 854),
        entry_size=Size(54, 62),
        popup_roi=(Point(25, 275), Point(895, 875)),
        group_roi=(Point(35, 290), Point(215, 850)),
        team_roi=(Point(230, 290), Point(835, 795)),
        deploy_roi=(Point(430, 795), Point(635, 872)),
        default_deploy_center=Point(533, 833),
        group_swipe_start=Point(124, 760),
        group_swipe_end=Point(124, 360),
        team_swipe_start=Point(520, 720),
        team_swipe_end=Point(520, 360),
        dismiss_point=Point(1100, 450),
        has_deploy_button=True,
        equip_icon_x=None,
    ),
}

# 向后兼容的默认常量（以御魂详情页布局为基准）
BATTLE_PRESET_ENTRY_BUTTONS: dict[Scene, tuple[Point, Size]] = {
    scene: (layout.entry_center, layout.entry_size)
    for scene, layout in BATTLE_PRESET_LAYOUTS.items()
}
_DEFAULT_LAYOUT = BATTLE_PRESET_LAYOUTS[Scene.SOUL_ZONE_DETAIL]
BATTLE_PRESET_GROUP_ROI: tuple[Point, Point] = _DEFAULT_LAYOUT.group_roi
BATTLE_PRESET_TEAM_ROI: tuple[Point, Point] = _DEFAULT_LAYOUT.team_roi
BATTLE_PRESET_DEPLOY_ROI: tuple[Point, Point] = _DEFAULT_LAYOUT.deploy_roi
BATTLE_PRESET_CONFIRM_ROI: tuple[Point, Point] = (Point(460, 260), Point(1140, 660))

# 按钮中心兜底坐标
DEFAULT_DEPLOY_BUTTON_CENTER = _DEFAULT_LAYOUT.default_deploy_center
DEFAULT_CONFIRM_BUTTON_CENTER = Point(941, 531)

# 点击弹窗外空白处收起「队伍预设」弹窗
BATTLE_PRESET_DISMISS_POINT = _DEFAULT_LAYOUT.dismiss_point

# 列表滑动起止坐标（向下浏览更多条目）
BATTLE_PRESET_GROUP_SWIPE_START = _DEFAULT_LAYOUT.group_swipe_start
BATTLE_PRESET_GROUP_SWIPE_END = _DEFAULT_LAYOUT.group_swipe_end
BATTLE_PRESET_TEAM_SWIPE_START = _DEFAULT_LAYOUT.team_swipe_start
BATTLE_PRESET_TEAM_SWIPE_END = _DEFAULT_LAYOUT.team_swipe_end

# 阴阳师队伍预设左侧栏常见的内置/高频分组名称（用于辅助判断弹窗已打开，避免背景文字误判）
_KNOWN_PRESET_GROUP_HINTS: tuple[str, ...] = (
    "默认",
    "御魂",
    "逢魔",
    "斗技",
    "秘闻",
    "爬塔",
    "结界突破",
    "探索",
    "道馆",
    "狩猎",
    "契灵",
    "日常",
    "活动",
)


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


def raise_if_preset_not_found(
    result: Optional[BattlePresetResult], spec: str
) -> None:
    """若显式指定的预设分组或阵容未找到，直接抛出 RuntimeError 中止当前任务。"""
    if result is None:
        return
    if result.status == BattlePresetStatus.GROUP_NOT_FOUND:
        seen = "、".join(result.seen_labels) if result.seen_labels else "无"
        raise RuntimeError(
            f"未找到预设分组（配置:「{spec}」，可见分组: {seen}）"
        )
    if result.status == BattlePresetStatus.TEAM_NOT_FOUND:
        seen = "、".join(result.seen_labels) if result.seen_labels else "无"
        raise RuntimeError(
            f"未找到预设阵容（配置:「{spec}」，可见阵容: {seen}）"
        )


def get_battle_preset_layout(scene: Scene) -> Optional[BattlePresetLayout]:
    """返回指定战斗场景对应的预设弹窗坐标布局。"""
    return BATTLE_PRESET_LAYOUTS.get(scene)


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


def inspect_battle_preset_deploy(
    screen: np.ndarray,
    scene: Scene = Scene.SOUL_ZONE_DETAIL,
) -> Optional[Point]:
    """检测「队伍预设」弹窗底部的「出战」按钮，存在时返回按钮中心坐标。"""
    layout = BATTLE_PRESET_LAYOUTS.get(scene, _DEFAULT_LAYOUT)
    if not layout.has_deploy_button:
        return None
    results = _ocr_roi(screen, layout.deploy_roi)
    if not results:
        return None
    for item in results:
        # 严格匹配独立「出战」按钮，避免误匹配底部提示语「预设队伍中式神数量必须满5人才能出战」
        norm = _normalize_label(item.text)
        if norm in ("出战", "出戰"):
            return _ocr_box_center(item.box, layout.deploy_roi[0])
    return None


def _has_preset_group_column(
    screen: np.ndarray,
    layout: BattlePresetLayout,
    *,
    target_group: str = "",
) -> bool:
    """通过左侧分组栏的特征文字判断「队伍预设」弹窗是否已打开。"""
    results = _ocr_roi(screen, layout.group_roi)
    if not results:
        return False
    norm_target = _normalize_label(target_group) if target_group else ""
    hint_hits = 0
    for item in results:
        norm = _normalize_label(item.text)
        if not norm:
            continue
        if norm == "默认":
            return True
        if norm_target and (norm == norm_target or norm_target in norm):
            hint_hits += 1
        elif any(hint in norm for hint in _KNOWN_PRESET_GROUP_HINTS):
            hint_hits += 1
    return hint_hits >= 2


def is_battle_preset_popup_open(
    screen: np.ndarray,
    scene: Scene = Scene.SOUL_ZONE_DETAIL,
    *,
    target_group: str = "",
) -> bool:
    """综合检测指定战斗场景的「队伍预设」弹窗是否处于打开状态。"""
    layout = BATTLE_PRESET_LAYOUTS.get(scene, _DEFAULT_LAYOUT)
    if inspect_battle_preset_deploy(screen, scene) is not None:
        return True
    return _has_preset_group_column(screen, layout, target_group=target_group)


def inspect_battle_preset_confirm(screen: np.ndarray) -> Optional[Point]:
    """检测御魂不一致出战确认框或一键更换预设御魂确认框，存在时返回「确定」按钮中心。"""
    results = _ocr_roi(screen, BATTLE_PRESET_CONFIRM_ROI)
    if not results:
        return None
    full_text = "".join(item.text for item in results)
    has_prompt = (
        "不一致" in full_text
        or "自动装配" in full_text
        or "装配御魂" in full_text
        or "预设御魂" in full_text
        or "更换" in full_text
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
        labels: list[str] = []
        for item in results:
            txt = item.text.strip()
            norm = _normalize_label(txt)
            if not norm:
                continue
            labels.append(norm)
            if norm not in seen_norm:
                seen_norm.add(norm)
                seen_ordered.append(txt)
        matched = _match_text_in_ocr_results(results, roi[0], target_text)
        return frame, matched, tuple(labels)

    def _settle_hit(
        hit_screen: np.ndarray, hit_found: tuple[Point, str]
    ) -> tuple[np.ndarray, Point, str]:
        # 滑动后等待列表惯性回弹彻底静止，避免点击到滚动途中的临时 y 坐标
        cur_screen, cur_pt, cur_label = hit_screen, hit_found[0], hit_found[1]
        for _ in range(2):
            sleep_fn(0.14)
            re_screen, re_found, _ = _scan()
            if re_found is None:
                continue
            dy = abs(re_found[0].y - cur_pt.y)
            cur_screen, cur_pt, cur_label = re_screen, re_found[0], re_found[1]
            if dy <= 6:
                break
        return cur_screen, cur_pt, cur_label

    screen, found, prev_sig = _scan()
    if found is not None:
        return (screen, found[0], found[1]), tuple(seen_ordered)

    if not prev_sig or scroll_limit == 0:
        return None, tuple(seen_ordered)

    down_moved = False
    for scroll_idx in range(scroll_limit):
        logger.debug(
            "预设弹窗%s向下滑动查找「%s」(%d/%d)",
            list_label,
            target_text,
            scroll_idx + 1,
            scroll_limit,
        )
        bot.controller.swipe(
            swipe_down_start, swipe_down_end, duration=swipe_duration
        )
        sleep_fn(random.uniform(0.40, 0.65))
        screen, found, cur_sig = _scan()
        if found is not None:
            return _settle_hit(screen, found), tuple(seen_ordered)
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
        sleep_fn(random.uniform(0.40, 0.65))
        screen, found, cur_sig = _scan()
        if found is not None:
            return _settle_hit(screen, found), tuple(seen_ordered)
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
        sleep_fn(random.uniform(0.35, 0.60))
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
    scene: Scene = Scene.SOUL_ZONE_DETAIL,
    target_group: str = "",
    sleep_fn: Callable[[float], None],
) -> None:
    """若「队伍预设」弹窗仍处于打开状态，点击弹窗外空白区域将其关闭。"""
    layout = BATTLE_PRESET_LAYOUTS.get(scene, _DEFAULT_LAYOUT)
    screen = bot.capturer.capture()
    if is_battle_preset_popup_open(screen, scene, target_group=target_group):
        bot.controller.click(layout.dismiss_point, Size(40, 40))
        sleep_fn(random.uniform(0.35, 0.55))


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

    layout = get_battle_preset_layout(scene)
    if layout is None:
        logger.warning("场景 %s 暂不支持战斗内队伍预设切换", scene.name)
        return BattlePresetResult(
            applied=False, status=BattlePresetStatus.UNSUPPORTED_SCENE
        )

    retries = max(1, action_retries)

    # 1. 点击「队伍预设」按钮打开弹窗
    initial_screen = bot.capturer.capture()
    popup_open = is_battle_preset_popup_open(
        initial_screen, scene, target_group=group_name
    )
    deploy_pt: Optional[Point] = inspect_battle_preset_deploy(initial_screen, scene)
    if not popup_open:
        for attempt in range(retries):
            logger.info(
                "在 %s 点击「队伍预设」@ (%d, %d) (%d/%d)",
                scene.name,
                layout.entry_center.x,
                layout.entry_center.y,
                attempt + 1,
                retries,
            )
            bot.controller.click(layout.entry_center, layout.entry_size)
            sleep_fn(random.uniform(0.35, 0.60))
            deadline = time_fn() + max(0.5, open_timeout)
            while True:
                frame = bot.capturer.capture()
                deploy_pt = inspect_battle_preset_deploy(frame, scene)
                if deploy_pt is not None or _has_preset_group_column(
                    frame, layout, target_group=group_name
                ):
                    popup_open = True
                    break
                if time_fn() >= deadline:
                    break
                sleep_fn(0.18)
            if popup_open:
                break

    if not popup_open:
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
                roi=layout.group_roi,
                target_text=group_name,
                swipe_down_start=layout.group_swipe_start,
                swipe_down_end=layout.group_swipe_end,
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
            sleep_fn(random.uniform(0.35, 0.60))

            team_hit, seen_teams = _search_scrollable_roi(
                bot,
                roi=layout.team_roi,
                target_text=team_name,
                swipe_down_start=layout.team_swipe_start,
                swipe_down_end=layout.team_swipe_end,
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
                roi=layout.team_roi,
                target_text=team_name,
                swipe_down_start=layout.team_swipe_start,
                swipe_down_end=layout.team_swipe_end,
                max_scrolls=max_team_scrolls,
                swipe_duration=0.38,
                list_label="阵容",
                sleep_fn=sleep_fn,
            )
            all_seen_teams = list(seen_teams)
            if team_hit is None:
                frame = bot.capturer.capture()
                visible_groups = _ocr_roi(frame, layout.group_roi)
                tried_groups: set[str] = set()
                for grp_item in visible_groups:
                    norm_grp = _normalize_label(grp_item.text)
                    if not norm_grp or norm_grp in tried_groups:
                        continue
                    tried_groups.add(norm_grp)
                    grp_pt = _ocr_box_center(grp_item.box, layout.group_roi[0])
                    logger.debug(
                        "当前分组未找到「%s」，切换分组「%s」继续查找",
                        team_name,
                        grp_item.text.strip(),
                    )
                    bot.controller.click(grp_pt, Size(40, 110))
                    sleep_fn(random.uniform(0.35, 0.60))
                    team_hit, grp_seen = _search_scrollable_roi(
                        bot,
                        roi=layout.team_roi,
                        target_text=team_name,
                        swipe_down_start=layout.team_swipe_start,
                        swipe_down_end=layout.team_swipe_end,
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

        def _equip_via_card_icon() -> BattlePresetResult:
            assert layout.equip_icon_x is not None
            cur_team_pt = team_pt
            for attempt in range(retries):
                if attempt > 0:
                    # 重试前重新定位当前静止帧中的目标阵容行，避免沿用旧坐标误点相邻行
                    refreshed_frame = bot.capturer.capture()
                    refreshed_ocr = _ocr_roi(refreshed_frame, layout.team_roi)
                    refreshed_hit = _match_text_in_ocr_results(
                        refreshed_ocr, layout.team_roi[0], team_name
                    )
                    if refreshed_hit is not None:
                        cur_team_pt = refreshed_hit[0]
                equip_pt = Point(layout.equip_icon_x, int(cur_team_pt.y))
                logger.info(
                    "在 %s 点击预设「%s」一键切换御魂图标 @ (%d, %d) (%d/%d)",
                    scene.name,
                    matched_team,
                    equip_pt.x,
                    equip_pt.y,
                    attempt + 1,
                    retries,
                )
                bot.controller.click(equip_pt, Size(26, 26))
                sleep_fn(random.uniform(0.35, 0.60))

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
                        _dismiss_popup_if_open(
                            bot,
                            scene=scene,
                            target_group=group_name,
                            sleep_fn=sleep_fn,
                        )
                        result.applied = True
                        result.souls_equipped = True
                        result.status = BattlePresetStatus.APPLIED_WITH_SOULS
                        logger.info(
                            "已为预设阵容「%s」切换对应御魂",
                            matched_team,
                        )
                        return result

                    toast = inspect_equip_toast(after)
                    if toast is EquipSoulsStopReason.ALREADY_EQUIPPED:
                        _dismiss_popup_if_open(
                            bot,
                            scene=scene,
                            target_group=group_name,
                            sleep_fn=sleep_fn,
                        )
                        result.applied = True
                        result.souls_equipped = False
                        result.status = BattlePresetStatus.APPLIED
                        logger.info(
                            "预设阵容「%s」正在使用预设御魂，无需重复切换",
                            matched_team,
                        )
                        return result
                    if toast is EquipSoulsStopReason.EQUIPPED:
                        _dismiss_popup_if_open(
                            bot,
                            scene=scene,
                            target_group=group_name,
                            sleep_fn=sleep_fn,
                        )
                        result.applied = True
                        result.souls_equipped = True
                        result.status = BattlePresetStatus.APPLIED_WITH_SOULS
                        logger.info("预设阵容「%s」御魂切换成功", matched_team)
                        return result
                    if toast is EquipSoulsStopReason.PRESET_INCOMPLETE:
                        _dismiss_popup_if_open(
                            bot,
                            scene=scene,
                            target_group=group_name,
                            sleep_fn=sleep_fn,
                        )
                        logger.warning(
                            "预设阵容「%s」未完成全队预设，无法一键切换御魂",
                            matched_team,
                        )
                        result.applied = False
                        result.status = BattlePresetStatus.APPLIED
                        return result

                    if time_fn() >= deadline:
                        break
                    sleep_fn(0.18)

            _dismiss_popup_if_open(
                bot, scene=scene, target_group=group_name, sleep_fn=sleep_fn
            )
            result.applied = True
            result.status = BattlePresetStatus.APPLIED
            logger.info("已完成预设「%s」御魂切换点击（未检测到确认弹窗）", matched_team)
            return result

        # 探索副本等无底部「出战」栏的场景：直接在卡片右侧点击「一键装备御魂」图标切换御魂
        if not layout.has_deploy_button and layout.equip_icon_x is not None:
            return _equip_via_card_icon()

        logger.info("选中预设阵容「%s」@ (%d, %d)", matched_team, team_pt.x, team_pt.y)
        bot.controller.click(team_pt, Size(44, 240))
        sleep_fn(random.uniform(0.35, 0.60))
        after_select = bot.capturer.capture()
        detected_deploy = inspect_battle_preset_deploy(after_select, scene)

        # 御魂详情等场景下，若预设队伍不满 5 人，底部不显示「出战」按钮而显示提示语；
        # 此时以选中该阵容后的实际画面为准，改点卡片右侧「一键切换御魂」图标并收起弹窗。
        if detected_deploy is None and layout.equip_icon_x is not None:
            logger.info(
                "在 %s 预设「%s」无底部「出战」按钮，改用卡片右侧一键切换御魂",
                scene.name,
                matched_team,
            )
            return _equip_via_card_icon()

        # 3. 点击「出战」，并处理可能出现的御魂不一致确认弹窗
        for attempt in range(retries):
            cur_frame = after_select if attempt == 0 else bot.capturer.capture()
            btn_pt = (
                (detected_deploy if attempt == 0 else None)
                or inspect_battle_preset_deploy(cur_frame, scene)
                or deploy_pt
                or layout.default_deploy_center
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
            sleep_fn(random.uniform(0.35, 0.60))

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

                still_open = is_battle_preset_popup_open(
                    after, scene, target_group=group_name
                )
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
        _dismiss_popup_if_open(
            bot, scene=scene, target_group=group_name, sleep_fn=sleep_fn
        )
        result.applied = True
        result.status = BattlePresetStatus.APPLIED
        return result
    finally:
        if not result.applied:
            _dismiss_popup_if_open(
                bot, scene=scene, target_group=group_name, sleep_fn=sleep_fn
            )
