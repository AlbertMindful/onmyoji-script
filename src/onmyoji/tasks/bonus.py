"""加成（Buff）自动开关与跨任务智能复用管理模块。

支持按就近原则在庭院（Scene.COURTYARD）、探索大地图（Scene.EXPLORATION_MAP）、
御魂详情页（Scene.SOUL_ZONE_DETAIL）、探索副本内（Scene.EXPLORATION_STAGE）
及战斗准备界面（Scene.BATTLE_PREPARE）识别并切换分割线上方的 6 种可开关加成：
- 觉醒材料加成（awakening）
- 御魂掉落加成（soul）
- 金币50%加成（coin_50）
- 金币100%加成（coin_100）
- 经验100%加成（exp_100）
- 经验50%加成（exp_50）

注意：
1. 庭院与探索大地图可以看到并切换账号拥有的全部加成（超出单屏时自动下滑翻页）；
   御魂详情页可见御魂/金币/经验加成；探索副本内可见金币/经验加成；
   战斗准备界面只显示当前副本相关的加成。
2. 账号拥有的加成不固定（部分加成可能未拥有或已过期），若用户选择的某项加成在弹窗中
   不存在，将给出警告并跳过该项继续运行，不会阻塞或中断任务。
3. 结界突破的战斗准备界面虽然有「加成」按钮，但游戏会提示不能开启加成，
   因此结界突破及相关场景的加成切换必须回到庭院执行。
4. 开关开启时右侧图标会持续旋转，因此状态识别仅采样开关左侧纯色条区域
   （金黄色=开启，暗红色=关闭），完全不受旋转图标影响。
5. `BonusManager` 在整条任务队列或脚本会话中共享，自动按差集复用已开启的加成，
   仅在目标加成集合发生变化时关闭多余项、开启新增项，并在会话结束时统一关闭
   本次会话开启的加成。
"""

from __future__ import annotations

from dataclasses import dataclass
import enum
import inspect
import random
import re
import time
from typing import Callable, Iterable, Optional, Union

import numpy as np

from onmyoji.bot import Bot
from onmyoji.logger import get_logger
from onmyoji.tasks.equip_souls import _ocr_box_center, _ocr_roi
from onmyoji.types.scene import Scene
from onmyoji.types.types import Point, Size

logger = get_logger("tasks.bonus")


class BonusType(enum.Enum):
    """阴阳师可手动开关的 6 种限时加成（位于加成弹窗分割线上方）。"""

    AWAKENING = "awakening"
    SOUL = "soul"
    COIN_50 = "coin_50"
    COIN_100 = "coin_100"
    EXP_100 = "exp_100"
    EXP_50 = "exp_50"


BONUS_ORDER: tuple[BonusType, ...] = (
    BonusType.AWAKENING,
    BonusType.SOUL,
    BonusType.COIN_50,
    BonusType.COIN_100,
    BonusType.EXP_100,
    BonusType.EXP_50,
)

BONUS_LABELS: dict[BonusType, str] = {
    BonusType.AWAKENING: "觉醒",
    BonusType.SOUL: "御魂",
    BonusType.COIN_50: "金币50%",
    BonusType.COIN_100: "金币100%",
    BonusType.EXP_100: "经验100%",
    BonusType.EXP_50: "经验50%",
}

_BONUS_ALIASES: dict[str, BonusType] = {
    "awakening": BonusType.AWAKENING,
    "awake": BonusType.AWAKENING,
    "juexing": BonusType.AWAKENING,
    "觉醒": BonusType.AWAKENING,
    "觉醒材料": BonusType.AWAKENING,
    "soul": BonusType.SOUL,
    "orochi": BonusType.SOUL,
    "yuhun": BonusType.SOUL,
    "御魂": BonusType.SOUL,
    "八岐大蛇": BonusType.SOUL,
    "coin50": BonusType.COIN_50,
    "gold50": BonusType.COIN_50,
    "jinbi50": BonusType.COIN_50,
    "金币50": BonusType.COIN_50,
    "coin100": BonusType.COIN_100,
    "coin": BonusType.COIN_100,
    "gold100": BonusType.COIN_100,
    "gold": BonusType.COIN_100,
    "jinbi": BonusType.COIN_100,
    "jinbi100": BonusType.COIN_100,
    "金币": BonusType.COIN_100,
    "金币100": BonusType.COIN_100,
    "exp100": BonusType.EXP_100,
    "jingyan100": BonusType.EXP_100,
    "经验100": BonusType.EXP_100,
    "exp50": BonusType.EXP_50,
    "jingyan50": BonusType.EXP_50,
    "经验50": BonusType.EXP_50,
}

# 各场景下加成弹窗可见且可操作的类型集合
COURTYARD_VISIBLE_BONUSES: frozenset[BonusType] = frozenset(BONUS_ORDER)
EXPLORATION_PREPARE_BONUSES: frozenset[BonusType] = frozenset(
    {BonusType.COIN_50, BonusType.COIN_100, BonusType.EXP_100, BonusType.EXP_50}
)
SOUL_ZONE_PREPARE_BONUSES: frozenset[BonusType] = frozenset(
    {BonusType.SOUL, BonusType.COIN_50, BonusType.COIN_100, BonusType.EXP_100, BonusType.EXP_50}
)
AWAKENING_ZONE_PREPARE_BONUSES: frozenset[BonusType] = frozenset(
    {BonusType.AWAKENING, BonusType.COIN_50, BonusType.COIN_100, BonusType.EXP_100, BonusType.EXP_50}
)
# 结界突破战斗准备界面虽然能打开弹窗，但游戏禁止在此开启加成
REALM_RAID_PREPARE_BONUSES: frozenset[BonusType] = frozenset()

TASK_PREPARE_VISIBLE_BONUSES: dict[str, frozenset[BonusType]] = {
    "explore": EXPLORATION_PREPARE_BONUSES,
    "exploration": EXPLORATION_PREPARE_BONUSES,
    "soul_zone": SOUL_ZONE_PREPARE_BONUSES,
    "soul": SOUL_ZONE_PREPARE_BONUSES,
    "awakening_zone": AWAKENING_ZONE_PREPARE_BONUSES,
    "awakening": AWAKENING_ZONE_PREPARE_BONUSES,
    "realm_raid": REALM_RAID_PREPARE_BONUSES,
    "raid": REALM_RAID_PREPARE_BONUSES,
}

# 非战斗准备场景各自弹窗中可见且可操作的加成集合
SCENE_VISIBLE_BONUSES: dict[Scene, frozenset[BonusType]] = {
    Scene.COURTYARD: COURTYARD_VISIBLE_BONUSES,
    Scene.EXPLORATION_MAP: COURTYARD_VISIBLE_BONUSES,
    Scene.SOUL_ZONE_DETAIL: SOUL_ZONE_PREPARE_BONUSES,
    Scene.AWAKENING_ZONE_DETAIL: AWAKENING_ZONE_PREPARE_BONUSES,
    Scene.EXPLORATION_STAGE: EXPLORATION_PREPARE_BONUSES,
}

# 入口按钮坐标（1600×900 实测）
BONUS_ENTRY_BUTTONS: dict[Scene, tuple[Point, Size]] = {
    Scene.COURTYARD: (Point(473, 68), Size(56, 56)),
    Scene.EXPLORATION_MAP: (Point(531, 57), Size(56, 56)),
    Scene.SOUL_ZONE_DETAIL: (Point(550, 63), Size(56, 56)),
    Scene.AWAKENING_ZONE_DETAIL: (Point(681, 62), Size(56, 56)),
    Scene.EXPLORATION_STAGE: (Point(793, 55), Size(56, 56)),
    Scene.BATTLE_PREPARE: (Point(170, 854), Size(54, 62)),
}

# 加成弹窗 ROI（各场景完全一致）
BONUS_POPUP_ROI: tuple[Point, Point] = (Point(445, 135), Point(1155, 675))
BONUS_TEXT_ROI: tuple[Point, Point] = (Point(530, 150), Point(960, 620))
BONUS_RIGHT_ROI: tuple[Point, Point] = (Point(960, 150), Point(1120, 620))

# 开关条状态采样与点击区域（避开 x=[1075..1110] 旋转勾玉图标）
BONUS_BAR_X_START = 965
BONUS_BAR_X_END = 1075
BONUS_BAR_HALF_H = 12
BONUS_SWITCH_CLICK_X = 1038
BONUS_SWITCH_CLICK_SIZE = Size(28, 100)
# 弹窗内可安全点击的开关 y 范围（避开顶部裁切边缘与底部云纹遮挡）
BONUS_SAFE_CLICK_Y_MIN = 180
BONUS_SAFE_CLICK_Y_MAX = 600
# 弹窗内向下翻页手势（从下往上拖动约 240px，覆盖 2~3 行加成）
BONUS_SCROLL_START = Point(760, 520)
BONUS_SCROLL_END = Point(760, 280)
BONUS_DISMISS_POINT = Point(250, 450)
BONUS_DISMISS_POINTS: dict[Scene, Point] = {
    # 御魂/觉醒详情页左侧 x=110..310 是层数列表（玖层在 y≈423），点击右侧空白避免误触切层
    Scene.SOUL_ZONE_DETAIL: Point(1380, 580),
    Scene.AWAKENING_ZONE_DETAIL: Point(1380, 580),
    # 探索大地图左下角有结界突破等入口，点击左上天空空白区域更安全
    Scene.EXPLORATION_MAP: Point(250, 200),
}
BONUS_DISMISS_SIZE = Size(40, 40)

BonusInput = Union[None, BonusType, str, Iterable[Union[BonusType, str]]]


def normalize_bonus(value: Union[BonusType, str]) -> BonusType:
    """将单个加成名称/别名归一化为 BonusType。"""
    if isinstance(value, BonusType):
        return value
    raw = str(value or "").strip()
    key = re.sub(r"[\s_\-%％]+", "", raw.lower())
    if key.endswith("加成"):
        key = key[:-2]
    if key in _BONUS_ALIASES:
        return _BONUS_ALIASES[key]
    supported = ", ".join(b.value for b in BONUS_ORDER)
    raise ValueError(f"不支持的加成类型: {raw!r}（可选: {supported}）")


def normalize_bonuses(values: BonusInput) -> tuple[BonusType, ...]:
    """将各种形式的加成配置归一化为去重且按固定顺序排列的元组。"""
    if values is None:
        return ()
    items: list[Union[BonusType, str]] = []
    if isinstance(values, BonusType):
        items.append(values)
    elif isinstance(values, str):
        for part in re.split(r"[,，、;；+\s]+", values.strip()):
            if part:
                items.append(part)
    else:
        for elem in values:
            if elem is None:
                continue
            if isinstance(elem, str):
                for part in re.split(r"[,，、;；+\s]+", elem.strip()):
                    if part:
                        items.append(part)
            else:
                items.append(elem)

    parsed = {normalize_bonus(item) for item in items}
    return tuple(b for b in BONUS_ORDER if b in parsed)


def format_bonuses(values: BonusInput, sep: str = "+") -> str:
    """格式化加成列表用于日志和 TUI 展示。"""
    normalized = normalize_bonuses(values)
    if not normalized:
        return ""
    return sep.join(BONUS_LABELS[b] for b in normalized)


@dataclass(frozen=True)
class BonusRow:
    """加成弹窗中识别到的单行可开关加成。"""

    bonus_type: BonusType
    center_y: int
    is_on: bool
    label: str = ""


@dataclass
class BonusApplyResult:
    """单次加成弹窗切换操作的结果。"""

    success: bool = True
    scene: Optional[Scene] = None
    turned_on: tuple[BonusType, ...] = ()
    turned_off: tuple[BonusType, ...] = ()
    missing: tuple[BonusType, ...] = ()
    observed_on: tuple[BonusType, ...] = ()
    observed_all: tuple[BonusType, ...] = ()


def classify_switch_on(bar_bgr: np.ndarray) -> Optional[bool]:
    """根据开关左侧纯色条的 BGR 均值判断开关状态（抗半透明庭院背景亮度波动）。

    实测（1600×900）：
    - 开启（亮金黄色）: BGR ≈ (28~75, 134~145, 170~180) -> G - B >= 38 且 R - G <= 65
    - 关闭（暗深红色）: BGR ≈ (45~85, 45~90, 130~170)  -> R - G >= 45 且 G - B <= 30
    - 永久行 / 羊皮纸空白区域返回 None
    """
    if bar_bgr is None or bar_bgr.size == 0 or bar_bgr.ndim != 3:
        return None
    mean_b, mean_g, mean_r = bar_bgr.reshape(-1, 3).mean(axis=0)
    if (
        mean_r >= 115.0
        and mean_g >= 90.0
        and (mean_g - mean_b) >= 38.0
        and (mean_r - mean_g) <= 65.0
    ):
        return True
    if mean_r >= 100.0 and (mean_r - mean_g) >= 45.0 and (mean_g - mean_b) <= 30.0:
        return False
    return None


def _match_bonus_description(text: str) -> Optional[BonusType]:
    """将加成弹窗左侧描述文本映射到对应的 BonusType。"""
    cleaned = re.sub(r"\s+", "", text or "")
    if not cleaned:
        return None
    if "觉醒" in cleaned:
        return BonusType.AWAKENING
    if "御魂" in cleaned or "八岐大蛇" in cleaned or "大蛇" in cleaned:
        return BonusType.SOUL
    if "金币" in cleaned and "100" in cleaned:
        return BonusType.COIN_100
    if "金币" in cleaned and "50" in cleaned and "100" not in cleaned:
        return BonusType.COIN_50
    if "经验" in cleaned and "100" in cleaned:
        return BonusType.EXP_100
    if "经验" in cleaned and "50" in cleaned and "100" not in cleaned:
        return BonusType.EXP_50
    return None


def _locate_switch_row_state(
    screen: np.ndarray, approx_desc_y: int
) -> Optional[tuple[int, bool]]:
    """在描述行下方微调搜索开关条中心 y 并判定开关状态。"""
    h, w = screen.shape[:2]
    x0 = max(0, min(w - 1, BONUS_BAR_X_START))
    x1 = max(x0 + 1, min(w, BONUS_BAR_X_END))
    # 描述行通常位于整行上半部分，开关条中心比描述行略低约 12~16px
    for offset in (14, 10, 18, 6, 22, 0):
        cy = approx_desc_y + offset
        y0 = max(0, cy - BONUS_BAR_HALF_H)
        y1 = min(h, cy + BONUS_BAR_HALF_H)
        if y1 - y0 < 8:
            continue
        state = classify_switch_on(screen[y0:y1, x0:x1])
        if state is not None:
            return cy, state
    return None


def parse_bonus_popup(screen: np.ndarray) -> list[BonusRow]:
    """解析当前画面中的「加成」弹窗，返回分割线上方所有可开关加成行。"""
    if screen is None or screen.size == 0:
        return []

    text_items = _ocr_roi(screen, BONUS_TEXT_ROI)
    if not text_items:
        return []

    right_items = _ocr_roi(screen, BONUS_RIGHT_ROI)
    permanent_ys: list[int] = []
    for item in right_items:
        if "永久" in (item.text or ""):
            pt = _ocr_box_center(item.box, BONUS_RIGHT_ROI[0])
            permanent_ys.append(pt.y)

    rows_by_type: dict[BonusType, BonusRow] = {}
    for item in text_items:
        btype = _match_bonus_description(item.text)
        if btype is None or btype in rows_by_type:
            continue
        pt = _ocr_box_center(item.box, BONUS_TEXT_ROI[0])
        if any(abs(pt.y - py) <= 35 for py in permanent_ys):
            continue
        located = _locate_switch_row_state(screen, pt.y)
        if located is None:
            continue
        cy, is_on = located
        if any(abs(cy - py) <= 35 for py in permanent_ys):
            continue
        rows_by_type[btype] = BonusRow(
            bonus_type=btype,
            center_y=cy,
            is_on=is_on,
            label=item.text.strip(),
        )

    return sorted(rows_by_type.values(), key=lambda r: r.center_y)


def is_bonus_popup_open(screen: np.ndarray) -> bool:
    """检测「加成」弹窗当前是否已打开。"""
    return len(parse_bonus_popup(screen)) > 0


def _bonus_supports_kwarg(fn: Callable[..., object], name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    if name in sig.parameters:
        return True
    return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())


def _dismiss_bonus_popup(
    bot: Bot,
    *,
    scene: Optional[Scene] = None,
    retries: int = 2,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> None:
    """若加成弹窗仍处于打开状态，点击当前场景的安全空白区域将其关闭。"""
    dismiss_pt = BONUS_DISMISS_POINTS.get(scene, BONUS_DISMISS_POINT) if scene is not None else BONUS_DISMISS_POINT
    for _ in range(max(1, retries)):
        frame = bot.capturer.capture()
        if not is_bonus_popup_open(frame):
            return
        bot.controller.click(dismiss_pt, BONUS_DISMISS_SIZE)
        sleep_fn(random.uniform(0.35, 0.55))


def apply_bonus_changes(
    bot: Bot,
    scene: Scene,
    *,
    turn_on: BonusInput = (),
    turn_off: BonusInput = (),
    action_retries: int = 3,
    open_timeout: float = 3.0,
    toggle_confirm_timeout: float = 2.0,
    toggle_poll_interval: float = 0.10,
    max_scrolls: int = 3,
    sleep_fn: Callable[[float], None] = time.sleep,
    time_fn: Callable[[], float] = time.monotonic,
) -> BonusApplyResult:
    """在庭院或战斗准备界面打开「加成」弹窗，批量开启/关闭指定加成并校验状态（支持弹窗内下滑翻页）。"""
    want_on = set(normalize_bonuses(turn_on))
    want_off = set(normalize_bonuses(turn_off)) - want_on
    if not want_on and not want_off:
        return BonusApplyResult(success=True, scene=scene)

    entry = BONUS_ENTRY_BUTTONS.get(scene)
    if entry is None:
        logger.warning("场景 %s 不支持打开加成弹窗", scene.name)
        return BonusApplyResult(success=False, scene=scene)

    entry_center, entry_size = entry
    retries = max(1, action_retries)

    # 1. 打开加成弹窗
    frame = bot.capturer.capture()
    rows = parse_bonus_popup(frame)
    if not rows:
        for attempt in range(retries):
            logger.info(
                "在 %s 点击「加成」按钮 @ (%d, %d) (%d/%d)",
                scene.name,
                entry_center.x,
                entry_center.y,
                attempt + 1,
                retries,
            )
            bot.controller.click(entry_center, entry_size)
            sleep_fn(random.uniform(0.35, 0.55))
            deadline = time_fn() + max(0.5, open_timeout)
            while True:
                frame = bot.capturer.capture()
                rows = parse_bonus_popup(frame)
                if rows:
                    break
                if time_fn() >= deadline:
                    break
                sleep_fn(0.10)
            if rows:
                sleep_fn(random.uniform(0.35, 0.60))
                break

    if not rows:
        logger.warning("未能打开 %s 的「加成」弹窗", scene.name)
        return BonusApplyResult(success=False, scene=scene)

    turned_on: set[BonusType] = set()
    turned_off: set[BonusType] = set()
    missing: set[BonusType] = set()

    try:
        row_map = {row.bonus_type: row for row in rows}
        seen_rows: dict[BonusType, BonusRow] = dict(row_map)
        ordered_targets: list[tuple[BonusType, bool]] = [
            (b, False) for b in BONUS_ORDER if b in want_off
        ] + [(b, True) for b in BONUS_ORDER if b in want_on]
        pending: dict[BonusType, bool] = {b: state for b, state in ordered_targets}

        swipe_fn = getattr(bot.controller, "swipe", None)
        can_scroll = callable(swipe_fn) and max_scrolls > 0
        scrolls_done = 0
        reached_bottom = False

        while pending:
            for btype, target_state in ordered_targets:
                if btype not in pending:
                    continue
                row = row_map.get(btype)
                if row is None:
                    continue
                if row.is_on == target_state:
                    pending.pop(btype, None)
                    continue
                # 若该行位于弹窗底部云纹遮挡区且还能继续下滑，先推迟到下滑露出后再点击
                if (
                    row.center_y > BONUS_SAFE_CLICK_Y_MAX
                    and can_scroll
                    and not reached_bottom
                    and scrolls_done < max_scrolls
                ):
                    continue

                toggled = False
                for attempt in range(retries):
                    click_pt = Point(BONUS_SWITCH_CLICK_X, row.center_y)
                    action_name = "开启" if target_state else "关闭"
                    logger.info(
                        "%s加成「%s」@ (%d, %d) (%d/%d)",
                        action_name,
                        BONUS_LABELS[btype],
                        click_pt.x,
                        click_pt.y,
                        attempt + 1,
                        retries,
                    )
                    bot.controller.click(click_pt, BONUS_SWITCH_CLICK_SIZE)
                    # 点击后轮询等待网络回包与开关滑动动画稳定，避免未落地时重复点击导致反复开关
                    sleep_fn(random.uniform(0.35, 0.55))
                    confirm_deadline = time_fn() + max(0.0, toggle_confirm_timeout)
                    while True:
                        after = bot.capturer.capture()
                        # 优先直接采样该行开关色条（免全量 OCR，快速且稳定）
                        h_img, w_img = after.shape[:2]
                        x0 = max(0, min(w_img - 1, BONUS_BAR_X_START))
                        x1 = max(x0 + 1, min(w_img, BONUS_BAR_X_END))
                        y0 = max(0, row.center_y - BONUS_BAR_HALF_H)
                        y1 = min(h_img, row.center_y + BONUS_BAR_HALF_H)
                        fast_state = (
                            classify_switch_on(after[y0:y1, x0:x1])
                            if y1 - y0 >= 8
                            else None
                        )
                        if fast_state == target_state:
                            row = BonusRow(
                                bonus_type=row.bonus_type,
                                center_y=row.center_y,
                                is_on=target_state,
                                label=row.label,
                            )
                            row_map[btype] = row
                            seen_rows[btype] = row
                            toggled = True
                            break
                        if time_fn() >= confirm_deadline:
                            new_rows = parse_bonus_popup(after)
                            if new_rows:
                                row_map = {r.bonus_type: r for r in new_rows}
                                seen_rows.update(row_map)
                                updated = row_map.get(btype)
                                if updated is not None:
                                    row = updated
                                    if updated.is_on == target_state:
                                        toggled = True
                            break
                        sleep_fn(max(0.05, toggle_poll_interval))
                    if toggled:
                        break
                pending.pop(btype, None)
                if toggled:
                    if target_state:
                        turned_on.add(btype)
                    else:
                        turned_off.add(btype)
                    sleep_fn(random.uniform(0.30, 0.55))
                else:
                    logger.warning(
                        "切换加成「%s」至 %s 未确认生效",
                        BONUS_LABELS[btype],
                        "开启" if target_state else "关闭",
                    )

            if not pending:
                break
            if not (can_scroll and not reached_bottom and scrolls_done < max_scrolls):
                break

            prev_sig = tuple((r.bonus_type, r.center_y) for r in rows)
            logger.info(
                "在 %s 加成弹窗中向下滑动查找其余加成 (%d/%d)",
                scene.name,
                scrolls_done + 1,
                max_scrolls,
            )
            swipe_fn(BONUS_SCROLL_START, BONUS_SCROLL_END)
            sleep_fn(random.uniform(0.40, 0.60))
            scrolls_done += 1
            frame = bot.capturer.capture()
            new_rows = parse_bonus_popup(frame)
            if not new_rows:
                reached_bottom = True
                break
            rows = new_rows
            row_map = {r.bonus_type: r for r in rows}
            seen_rows.update(row_map)
            new_sig = tuple((r.bonus_type, r.center_y) for r in rows)
            if new_sig == prev_sig:
                reached_bottom = True

        for btype, _ in ordered_targets:
            if btype in pending and btype not in seen_rows:
                missing.add(btype)
                logger.warning(
                    "在 %s 的加成弹窗中未找到「%s」（可能当前未拥有或已过期），已跳过并继续运行",
                    scene.name,
                    BONUS_LABELS[btype],
                )

        observed_on = tuple(
            b for b in BONUS_ORDER if b in seen_rows and seen_rows[b].is_on
        )
        observed_all = tuple(b for b in BONUS_ORDER if b in seen_rows)
        all_ok = not missing and all(
            (b in seen_rows and seen_rows[b].is_on) for b in want_on
        ) and all(
            (b in seen_rows and not seen_rows[b].is_on) for b in want_off
        )
        return BonusApplyResult(
            success=all_ok,
            scene=scene,
            turned_on=tuple(b for b in BONUS_ORDER if b in turned_on),
            turned_off=tuple(b for b in BONUS_ORDER if b in turned_off),
            missing=tuple(b for b in BONUS_ORDER if b in missing),
            observed_on=observed_on,
            observed_all=observed_all,
        )
    finally:
        _dismiss_bonus_popup(bot, scene=scene, sleep_fn=sleep_fn)


class BonusManager:
    """跨任务 / 跨语句的智能加成复用管理器。

    核心规则：
    1. 维护当前会话中已启用并受管理的加成集合 `active_bonuses`。
    2. 任务切换时计算差集：
       - `to_on = desired - active`
       - `to_off = active - desired`
       若差集为空，直接复用现有加成，不打开任何弹窗（0 点击）。
    3. 就近原则切换：
       - 若当前场景（庭院、探索大地图、御魂详情页、探索副本内或非结界突破的战斗准备界面）
         可以直接打开加成弹窗且包含全部待变更的加成，则直接就地切换，不回庭院。
       - 否则（如结界突破准备界面、或当前场景缺少某项待切换加成）才导航回庭院一次性完成切换。
       - 若就地切换时实际弹窗缺少某些项，自动兜底回庭院补齐剩余项。
    4. 整个队列或脚本结束时调用 `cleanup()`，自动关闭本次会话开启的所有加成。
    """

    def __init__(
        self,
        *,
        apply_fn: Callable[..., BonusApplyResult] = apply_bonus_changes,
        action_retries: int = 3,
        sleep_fn: Optional[Callable[[float], None]] = None,
    ) -> None:
        self._apply_fn = apply_fn
        self._action_retries = max(1, int(action_retries))
        self._sleep_fn = sleep_fn
        self._active: set[BonusType] = set()
        self._managed: set[BonusType] = set()
        self._unavailable: set[BonusType] = set()
        self._synced: bool = False

    def _call_apply(
        self,
        bot: Bot,
        scene: Scene,
        *,
        sleep_fn: Optional[Callable[[float], None]] = None,
        **kwargs,
    ) -> BonusApplyResult:
        eff_sleep = sleep_fn if sleep_fn is not None else self._sleep_fn
        if eff_sleep is not None and _bonus_supports_kwarg(self._apply_fn, "sleep_fn"):
            kwargs["sleep_fn"] = eff_sleep
        return self._apply_fn(bot, scene, **kwargs)

    @property
    def active_bonuses(self) -> tuple[BonusType, ...]:
        """返回当前会话认为处于开启状态的受管理加成。"""
        return tuple(b for b in BONUS_ORDER if b in self._active)

    @property
    def managed_bonuses(self) -> tuple[BonusType, ...]:
        """返回由本会话开启、结束时应自动关闭的加成。"""
        return tuple(b for b in BONUS_ORDER if b in self._managed)

    @property
    def unavailable_bonuses(self) -> tuple[BonusType, ...]:
        """返回当前会话中已确认账号未拥有或已过期的加成。"""
        return tuple(b for b in BONUS_ORDER if b in self._unavailable)

    def reset(self) -> None:
        """清空本地追踪状态（不操作游戏）。"""
        self._active.clear()
        self._managed.clear()
        self._unavailable.clear()
        self._synced = False

    def _detect_scene(self, bot: Bot) -> Scene:
        detect_current = getattr(bot, "detect_current_scene", None)
        if callable(detect_current):
            try:
                res = detect_current()
                if isinstance(res, tuple) and res:
                    res = res[0]
                if isinstance(res, Scene):
                    return res
            except Exception:
                pass
        try:
            screen = bot.capturer.capture()
            return bot.scene_detector.detect(screen)
        except Exception:
            return Scene.UNKNOWN

    def _ensure_courtyard(self, bot: Bot) -> bool:
        scene = self._detect_scene(bot)
        if scene is Scene.COURTYARD:
            return True
        navigate_to = getattr(bot, "navigate_to", None)
        if callable(navigate_to):
            try:
                res = navigate_to(Scene.COURTYARD)
                return True if res is None else bool(res)
            except Exception as exc:
                logger.warning("导航回庭院切换加成失败: %s", exc)
                return False
        navigator = getattr(bot, "navigator", None)
        if navigator is None:
            return False
        try:
            return bool(navigator.goto(Scene.COURTYARD))
        except Exception as exc:
            logger.warning("导航回庭院切换加成失败: %s", exc)
            return False

    def _can_apply_in_battle_prepare(
        self,
        changed: set[BonusType],
        *,
        task_kind: str = "",
        allow_battle_prepare: bool = True,
    ) -> bool:
        if not allow_battle_prepare:
            return False
        kind = (task_kind or "").strip().lower()
        if kind in ("realm_raid", "raid"):
            return False
        visible = TASK_PREPARE_VISIBLE_BONUSES.get(kind)
        if visible is None:
            return False
        return changed.issubset(visible)

    def _can_apply_in_scene(
        self,
        scene: Scene,
        changed: set[BonusType],
        *,
        task_kind: str = "",
        allow_battle_prepare: bool = True,
    ) -> bool:
        """就近原则判定：当前场景能否直接打开加成弹窗并覆盖所有待变更项。"""
        if scene is Scene.COURTYARD:
            return True
        if scene is Scene.BATTLE_PREPARE:
            return self._can_apply_in_battle_prepare(
                changed,
                task_kind=task_kind,
                allow_battle_prepare=allow_battle_prepare,
            )
        if scene not in BONUS_ENTRY_BUTTONS:
            return False
        visible = SCENE_VISIBLE_BONUSES.get(scene)
        if visible is None:
            return False
        return changed.issubset(visible)

    def _record_apply_result(
        self,
        res: BonusApplyResult,
        to_on: set[BonusType],
        to_off: set[BonusType],
    ) -> None:
        observed_on_set = set(res.observed_on)
        observed_all_set = set(res.observed_all)
        self._unavailable.difference_update(observed_all_set | set(res.turned_on) | set(res.turned_off))
        for b in to_on:
            if b in observed_on_set or b in res.turned_on or (res.success and not observed_all_set):
                self._active.add(b)
                self._managed.add(b)
        for b in to_off:
            if (b in observed_all_set and b not in observed_on_set) or b in res.turned_off or (res.success and not observed_all_set):
                self._active.discard(b)
                self._managed.discard(b)

    def sync_for_task(
        self,
        bot: Bot,
        desired: BonusInput,
        *,
        task_kind: str = "",
        allow_battle_prepare: bool = True,
        force_check: bool = False,
        sleep_fn: Optional[Callable[[float], None]] = None,
    ) -> BonusApplyResult:
        """按目标加成集合执行差集同步；若与当前状态一致则直接复用。"""
        desired_set = set(normalize_bonuses(desired))
        if not desired_set and not self._active and not force_check:
            return BonusApplyResult(success=True)

        skipped_unavailable = (desired_set & self._unavailable) if not force_check else set()
        to_on = (desired_set - self._active) - skipped_unavailable
        to_off = self._active - desired_set

        if not to_on and not to_off and self._synced and not force_check:
            if skipped_unavailable:
                logger.warning(
                    "当前账号未拥有或已过期加成「%s」，已跳过并继续运行任务",
                    format_bonuses(skipped_unavailable),
                )
            elif desired_set:
                logger.info(
                    "加成已满足目标（%s），直接复用不重复切换",
                    format_bonuses(desired_set),
                )
            return BonusApplyResult(
                success=True,
                missing=tuple(b for b in BONUS_ORDER if b in skipped_unavailable),
                observed_on=self.active_bonuses,
            )

        changed = to_on | to_off
        if not changed and force_check and desired_set:
            to_on = set(desired_set)
            changed = set(desired_set)

        scene = self._detect_scene(bot)
        if self._can_apply_in_scene(
            scene,
            changed,
            task_kind=task_kind,
            allow_battle_prepare=allow_battle_prepare,
        ):
            target_scene = scene
        else:
            if scene is not Scene.COURTYARD:
                if not self._ensure_courtyard(bot):
                    logger.warning("无法进入庭院，跳过本次加成切换")
                    return BonusApplyResult(success=False, scene=scene)
            target_scene = Scene.COURTYARD

        logger.info(
            "在 %s 同步加成（开启: %s，关闭: %s）",
            target_scene.name,
            format_bonuses(to_on) or "无",
            format_bonuses(to_off) or "无",
        )
        res = self._call_apply(
            bot,
            target_scene,
            sleep_fn=sleep_fn,
            turn_on=tuple(b for b in BONUS_ORDER if b in to_on),
            turn_off=tuple(b for b in BONUS_ORDER if b in to_off),
            action_retries=self._action_retries,
        )
        self._record_apply_result(res, to_on, to_off)

        # 运行期兜底：若就近场景弹窗未显示部分加成，则回庭院补齐剩余项
        if target_scene is not Scene.COURTYARD and res.missing:
            missing_set = set(res.missing)
            rem_on = to_on & missing_set
            rem_off = to_off & missing_set
            if rem_on or rem_off:
                logger.info(
                    "当前场景 %s 缺少加成 %s，回庭院补齐剩余切换",
                    target_scene.name,
                    format_bonuses(missing_set),
                )
                if self._ensure_courtyard(bot):
                    fallback = self._call_apply(
                        bot,
                        Scene.COURTYARD,
                        sleep_fn=sleep_fn,
                        turn_on=tuple(b for b in BONUS_ORDER if b in rem_on),
                        turn_off=tuple(b for b in BONUS_ORDER if b in rem_off),
                        action_retries=self._action_retries,
                    )
                    self._record_apply_result(fallback, rem_on, rem_off)
                    res = BonusApplyResult(
                        success=fallback.success,
                        scene=Scene.COURTYARD,
                        turned_on=tuple(
                            b for b in BONUS_ORDER if b in set(res.turned_on) | set(fallback.turned_on)
                        ),
                        turned_off=tuple(
                            b for b in BONUS_ORDER if b in set(res.turned_off) | set(fallback.turned_off)
                        ),
                        missing=fallback.missing,
                        observed_on=fallback.observed_on,
                        observed_all=fallback.observed_all,
                    )

        # 若在全量加成场景（庭院 / 探索大地图）仍未找到某项加成，说明账号当前未拥有或已过期：
        # 给出警告并记录到 unavailable，继续运行后续任务而不阻塞
        if res.missing and res.scene in (Scene.COURTYARD, Scene.EXPLORATION_MAP):
            missing_set = set(res.missing)
            self._unavailable.update(missing_set)
            for b in missing_set:
                self._active.discard(b)
                self._managed.discard(b)
            logger.warning(
                "当前账号未拥有或已过期加成「%s」，已忽略并继续运行任务",
                format_bonuses(missing_set),
            )
            effective_on = to_on - missing_set
            effective_off = to_off - missing_set
            if all(b in self._active for b in effective_on) and all(
                b not in self._active for b in effective_off
            ):
                res.success = True

        if skipped_unavailable:
            res.missing = tuple(
                b for b in BONUS_ORDER if b in set(res.missing) | skipped_unavailable
            )

        if res.success:
            self._synced = True
        return res

    def turn_on(
        self,
        bot: Bot,
        bonuses: BonusInput,
        *,
        task_kind: str = "",
        allow_battle_prepare: bool = True,
        sleep_fn: Optional[Callable[[float], None]] = None,
    ) -> BonusApplyResult:
        """在保留当前已开启加成的基础上，额外开启指定加成。"""
        merged = self._active | set(normalize_bonuses(bonuses))
        return self.sync_for_task(
            bot,
            merged,
            task_kind=task_kind,
            allow_battle_prepare=allow_battle_prepare,
            sleep_fn=sleep_fn,
        )

    def turn_off(
        self,
        bot: Bot,
        bonuses: BonusInput,
        *,
        task_kind: str = "",
        allow_battle_prepare: bool = True,
        sleep_fn: Optional[Callable[[float], None]] = None,
    ) -> BonusApplyResult:
        """显式关闭指定加成（即使不是本会话开启的也会尝试关闭）。"""
        targets = set(normalize_bonuses(bonuses))
        if not targets:
            return BonusApplyResult(success=True)

        scene = self._detect_scene(bot)
        if self._can_apply_in_scene(
            scene,
            targets,
            task_kind=task_kind,
            allow_battle_prepare=allow_battle_prepare,
        ):
            target_scene = scene
        else:
            if scene is not Scene.COURTYARD:
                if not self._ensure_courtyard(bot):
                    return BonusApplyResult(success=False, scene=scene)
            target_scene = Scene.COURTYARD

        res = self._call_apply(
            bot,
            target_scene,
            sleep_fn=sleep_fn,
            turn_off=tuple(b for b in BONUS_ORDER if b in targets),
            action_retries=self._action_retries,
        )
        for b in targets:
            if b not in res.missing:
                self._active.discard(b)
                self._managed.discard(b)

        if target_scene is not Scene.COURTYARD and res.missing:
            missing_targets = targets & set(res.missing)
            if missing_targets and self._ensure_courtyard(bot):
                fallback = self._call_apply(
                    bot,
                    Scene.COURTYARD,
                    sleep_fn=sleep_fn,
                    turn_off=tuple(b for b in BONUS_ORDER if b in missing_targets),
                    action_retries=self._action_retries,
                )
                for b in missing_targets:
                    if b not in fallback.missing:
                        self._active.discard(b)
                        self._managed.discard(b)
                res = BonusApplyResult(
                    success=fallback.success,
                    scene=Scene.COURTYARD,
                    turned_on=res.turned_on,
                    turned_off=tuple(
                        b for b in BONUS_ORDER if b in set(res.turned_off) | set(fallback.turned_off)
                    ),
                    missing=fallback.missing,
                    observed_on=fallback.observed_on,
                    observed_all=fallback.observed_all,
                )

        if res.missing and res.scene in (Scene.COURTYARD, Scene.EXPLORATION_MAP):
            missing_set = set(res.missing)
            self._unavailable.update(missing_set)
            for b in missing_set:
                self._active.discard(b)
                self._managed.discard(b)
            logger.warning(
                "关闭加成时未找到「%s」（可能已过期或不存在），已忽略并继续",
                format_bonuses(missing_set),
            )
            effective_off = targets - missing_set
            if all(b not in self._active for b in effective_off):
                res.success = True

        return res

    def cleanup(
        self,
        bot: Bot,
        *,
        sleep_fn: Optional[Callable[[float], None]] = None,
    ) -> BonusApplyResult:
        """队列或脚本结束时，自动关闭本次会话开启的所有加成。"""
        to_close = set(self._managed) | set(self._active)
        if not to_close:
            self._unavailable.clear()
            return BonusApplyResult(success=True)

        logger.info(
            "任务结束，自动关闭本会话开启的加成: %s",
            format_bonuses(to_close),
        )
        res = self.turn_off(bot, to_close, allow_battle_prepare=False, sleep_fn=sleep_fn)
        if res.success:
            self._active.clear()
            self._managed.clear()
            self._unavailable.clear()
            self._synced = False
        return res
