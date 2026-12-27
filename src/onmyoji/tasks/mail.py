"""自动邮件奖励领取（含万华牌开卡处理与拟人化触发节奏）。

行为设计：
1. 在任意带有右上角信封图标的安全界面（庭院、探索地图、探索章节、探索副本等），
   通过模板匹配定位信封核心图标并检测其右上角红点（HSV 红色像素）。
2. 拟人化延迟触发：首次看到红点时不会像机器一样毫秒级点开，而是按人类习惯
   在 20~90 秒内（偶发 2~8 秒立即查看）自然找空闲安全点打开；领取或检查后进入
   3~7 分钟冷却，避免无奖励红点（如纯文本未读邮件）反复开关邮箱。
3. 完整状态机处理：
   - 点击信封进入邮箱 -> 有「一键领取」则点击
   - 弹出「获得奖励」-> 点击弹窗外边缘安全区关闭
   - 若领到万华牌进入「开启万华牌」-> 点击右上角「跳过」
   - 进入「获得万华牌」展示页 -> 点击右上角关闭「X」返回邮箱
   - 回到邮箱确认无「一键领取」后，若右侧邮箱标签仍有红点（例如纯文本未读公告）且存在「一键已读」按钮，则再点击「一键已读」清除红点
   - 确认无待处理红点后点击邮箱右上角「X」关闭，无缝回到原场景。
"""

from __future__ import annotations

from dataclasses import dataclass
import random
import time
from typing import Any, Callable, Optional

import cv2
import numpy as np

from onmyoji.logger import get_logger
from onmyoji.ocr_engine import ocr
from onmyoji.scenes import Mail
from onmyoji.types.types import Point, Size

logger = get_logger(__name__)

# 右上角信封图标搜索区域 (x1, y1, x2, y2)
_TOP_RIGHT_ROI = (1100, 0, 1600, 110)

# 邮箱界面右侧分类标签（「系统邮件」「特别邮件」等）右上角红点搜索区域 (x1, y1, x2, y2)
_MAILBOX_TAB_RED_DOT_ROI = (1535, 240, 1566, 620)

# 「获得奖励」弹窗外侧安全点击区（避开弹窗正文与底部/右侧按钮）
_REWARD_DISMISS_ZONES: tuple[tuple[Point, Size], ...] = (
    (Point(1440, 760), Size(100, 110)),
    (Point(140, 460), Size(140, 100)),
)

# 点击「一键领取」后弹出的「全部领取」二次确认弹窗标题与底部「确定」按钮区域 (1600x900 实测)
_CLAIM_CONFIRM_TITLE_ROI = (560, 50, 1020, 160)
_CLAIM_CONFIRM_BTN_ROI = (820, 675, 1075, 760)
_CLAIM_CONFIRM_FALLBACK_PT = Point(953, 716)


@dataclass(frozen=True)
class MailClaimConfig:
    """自动领邮件参数（默认自动无感运行）。"""

    enabled: bool = True
    # 首次发现红点后，多数情况下等待一段时间再顺手点开（更像人类）
    first_notice_delay_seconds: tuple[float, float] = (20.0, 90.0)
    # 少数情况下（例如 25% 概率）很快顺手点开
    quick_notice_probability: float = 0.25
    quick_notice_delay_seconds: tuple[float, float] = (2.0, 8.0)
    # 领取或检查完毕后的冷却时间（避免纯未读文本邮件红点导致反复开关）
    check_cooldown_seconds: tuple[float, float] = (180.0, 420.0)
    # 邮箱内点击与动画等待间隔
    click_delay_range: tuple[float, float] = (0.35, 0.70)
    # 模板匹配与红点像素阈值
    icon_match_threshold: float = 0.85
    template_threshold: float = 0.85
    wanhua_close_threshold: float = 0.80
    red_dot_min_pixels: int = 40
    tab_red_dot_min_pixels: int = 80
    # 单次打开邮箱的最大状态步数、最大「一键领取」与最大「一键已读」次数
    max_steps: int = 20
    max_claim_clicks: int = 3
    max_read_all_clicks: int = 2


def _match_template(
    screen: np.ndarray,
    template: np.ndarray,
    threshold: float,
    *,
    roi: Optional[tuple[int, int, int, int]] = None,
) -> Optional[tuple[Point, Size, float]]:
    """在全图或指定 ROI 内匹配模板，命中返回 (中心点, 尺寸, 置信度)。"""
    ox, oy = 0, 0
    region = screen
    if roi is not None:
        x1, y1, x2, y2 = roi
        region = screen[y1:y2, x1:x2]
        ox, oy = x1, y1
    th, tw = template.shape[:2]
    if region.shape[0] < th or region.shape[1] < tw:
        return None
    res = cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, max_loc = cv2.minMaxLoc(res)
    if max_val < threshold:
        return None
    cx = ox + max_loc[0] + tw // 2
    cy = oy + max_loc[1] + th // 2
    return Point(cx, cy), Size(th, tw), float(max_val)


def find_mail_icon_with_red_dot(
    screen: np.ndarray,
    *,
    icon_threshold: float = 0.85,
    red_dot_min_pixels: int = 40,
) -> Optional[Point]:
    """检测屏幕右上角是否存在带红点的邮件信封图标，命中返回信封中心点。"""
    matched = _match_template(
        screen,
        Mail.ICON_MAIL.image,
        icon_threshold,
        roi=_TOP_RIGHT_ROI,
    )
    if matched is None:
        return None

    center, size, _ = matched
    # 信封核心左上角坐标
    ex = center.x - size.width // 2
    ey = center.y - size.height // 2
    # 红点位于信封图标右上角外缘（相对核心左上角 dx=+36..+62, dy=-18..+8）
    h, w = screen.shape[:2]
    rx1 = max(0, ex + 36)
    ry1 = max(0, ey - 18)
    rx2 = min(w, ex + 62)
    ry2 = min(h, ey + 8)
    if rx2 <= rx1 or ry2 <= ry1:
        return None

    patch = screen[ry1:ry2, rx1:rx2]
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    red_mask = (
        ((hsv[:, :, 0] <= 10) | (hsv[:, :, 0] >= 170))
        & (hsv[:, :, 1] >= 140)
        & (hsv[:, :, 2] >= 140)
    )
    if int(np.sum(red_mask)) < red_dot_min_pixels:
        return None
    return center


def has_mailbox_red_dot(
    screen: np.ndarray,
    *,
    min_pixels: int = 80,
) -> bool:
    """检测邮箱主界面右侧标签栏（「系统邮件」等）是否仍有未读红点。"""
    h, w = screen.shape[:2]
    x1, y1, x2, y2 = _MAILBOX_TAB_RED_DOT_ROI
    rx1, ry1 = max(0, x1), max(0, y1)
    rx2, ry2 = min(w, x2), min(h, y2)
    if rx2 <= rx1 or ry2 <= ry1:
        return False

    patch = screen[ry1:ry2, rx1:rx2]
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    red_mask = (
        ((hsv[:, :, 0] <= 10) | (hsv[:, :, 0] >= 170))
        & (hsv[:, :, 1] >= 140)
        & (hsv[:, :, 2] >= 140)
    )
    num_labels, _, stats, _ = cv2.connectedComponentsWithStats(
        red_mask.astype(np.uint8)
    )
    for idx in range(1, num_labels):
        if int(stats[idx, cv2.CC_STAT_AREA]) >= min_pixels:
            return True
    return False


def find_mail_claim_confirm_button(screen: np.ndarray) -> Optional[Point]:
    """检测点击「一键领取」后弹出的「全部领取」二次确认弹窗，命中返回「确定」按钮中心坐标。"""
    if screen is None or getattr(screen, "ndim", 0) < 2:
        return None
    h, w = screen.shape[:2]
    tx1, ty1, tx2, ty2 = _CLAIM_CONFIRM_TITLE_ROI
    bx1, by1, bx2, by2 = _CLAIM_CONFIRM_BTN_ROI
    if h < by2 or w < bx2:
        return None
    title_res = ocr.recognize(screen[ty1:ty2, tx1:tx2])
    if not title_res:
        return None
    title_text = "".join(item.text.strip() for item in title_res if getattr(item, "text", None))
    if "全部领取" not in title_text:
        return None
    btn_res = ocr.recognize(screen[by1:by2, bx1:bx2])
    if btn_res:
        for item in btn_res:
            if "确定" in (item.text or ""):
                xs = [float(pt[0]) for pt in item.box]
                ys = [float(pt[1]) for pt in item.box]
                return Point(int(bx1 + (min(xs) + max(xs)) / 2.0), int(by1 + (min(ys) + max(ys)) / 2.0))
    return _CLAIM_CONFIRM_FALLBACK_PT


class MailClaimer:
    """带拟人化延迟与冷却控制的自动邮件奖励领取器。"""

    def __init__(
        self,
        config: Optional[MailClaimConfig] = None,
        *,
        time_fn: Callable[[], float] = time.monotonic,
        rng: Optional[random.Random] = None,
    ) -> None:
        self.config = config or MailClaimConfig()
        self._now = time_fn
        self._rng = rng or random.Random()
        self._first_seen_at: Optional[float] = None
        self._planned_claim_at: float = 0.0
        self._next_allowed_at: float = 0.0
        self.claims_performed: int = 0
        self.read_all_performed: int = 0
        self.wanhua_opened: int = 0

    def reset(self) -> None:
        self._first_seen_at = None
        self._planned_claim_at = 0.0
        self._next_allowed_at = 0.0

    def _sample_range(self, bounds: tuple[float, float]) -> float:
        low, high = bounds
        if high <= low:
            return max(0.0, low)
        return self._rng.uniform(low, high)

    def _should_claim_now(self, has_red_dot: bool) -> bool:
        now = self._now()
        if not has_red_dot:
            self._first_seen_at = None
            return False
        if now < self._next_allowed_at:
            return False
        if self._first_seen_at is None:
            self._first_seen_at = now
            if self._rng.random() < self.config.quick_notice_probability:
                delay = self._sample_range(self.config.quick_notice_delay_seconds)
            else:
                delay = self._sample_range(self.config.first_notice_delay_seconds)
            self._planned_claim_at = now + delay
            logger.debug("检测到邮件红点，拟人延迟 %.1fs 后顺手领取", delay)
            if delay > 0:
                return False
        return now >= self._planned_claim_at

    def maybe_claim(
        self,
        bot: Any,
        screen: np.ndarray,
        sleep_fn: Callable[[float], None],
        *,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> bool:
        """检查当前截图的邮件红点；满足拟人节奏条件时自动进邮箱领奖并返回原界面。"""
        if not self.config.enabled:
            return False

        mail_pos = find_mail_icon_with_red_dot(
            screen,
            icon_threshold=self.config.icon_match_threshold,
            red_dot_min_pixels=self.config.red_dot_min_pixels,
        )
        if not self._should_claim_now(mail_pos is not None):
            return False
        assert mail_pos is not None

        if on_status is not None:
            on_status("顺手领取邮件奖励中...")
        logger.info("检测到邮件红点，打开邮箱检查并领取奖励")

        try:
            self._run_claim_flow(bot, mail_pos, sleep_fn, on_status=on_status)
        finally:
            after = self._now()
            cooldown = self._sample_range(self.config.check_cooldown_seconds)
            self._next_allowed_at = after + cooldown
            self._first_seen_at = None
            logger.debug("邮件检查完毕，下次允许检查冷却 %.0fs", cooldown)

        return True

    def _run_claim_flow(
        self,
        bot: Any,
        mail_pos: Point,
        sleep_fn: Callable[[float], None],
        *,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> None:
        cfg = self.config
        bot.controller.click(mail_pos, Size(24, 28))
        sleep_fn(self._sample_range(cfg.click_delay_range))

        entered_mail_ui = False
        claim_clicks = 0
        read_all_clicks = 0
        closed_mailbox = False

        for _ in range(max(1, cfg.max_steps)):
            frame = bot.capturer.capture()

            # 1. 「开启万华牌」开卡界面 -> 点击右上角「跳过」
            skip_hit = _match_template(
                frame, Mail.BTN_WANHUA_SKIP.image, cfg.template_threshold
            )
            if skip_hit is not None:
                entered_mail_ui = True
                if on_status is not None:
                    on_status("跳过万华牌开卡动画...")
                logger.info("检测到「开启万华牌」界面，点击「跳过」")
                bot.controller.click(skip_hit[0], Size(30, 70))
                sleep_fn(self._sample_range(cfg.click_delay_range))
                continue

            # 2. 「获得万华牌」展示界面 -> 点击右上角关闭「X」返回邮箱
            wanhua_res_hit = _match_template(
                frame, Mail.LABEL_WANHUA_RESULT.image, cfg.template_threshold
            )
            if wanhua_res_hit is not None:
                entered_mail_ui = True
                close_hit = _match_template(
                    frame, Mail.BTN_WANHUA_CLOSE.image, cfg.wanhua_close_threshold
                )
                target = close_hit[0] if close_hit is not None else Point(1478, 82)
                if on_status is not None:
                    on_status("关闭万华牌展示界面...")
                logger.info("检测到「获得万华牌」界面，点击关闭返回邮箱")
                bot.controller.click(target, Size(32, 32))
                self.wanhua_opened += 1
                sleep_fn(self._sample_range(cfg.click_delay_range))
                continue

            # 3. 「获得奖励」弹窗 -> 点击弹窗外安全区关闭
            reward_hit = _match_template(
                frame, Mail.LABEL_REWARD_POPUP.image, cfg.template_threshold
            )
            if reward_hit is not None:
                entered_mail_ui = True
                zone_pt, zone_sz = self._rng.choice(_REWARD_DISMISS_ZONES)
                logger.info("检测到邮件「获得奖励」弹窗，点击空白处关闭")
                bot.controller.click(zone_pt, zone_sz)
                sleep_fn(self._sample_range(cfg.click_delay_range))
                continue

            # 4. 「邮箱」主界面 -> 有「一键领取」则领取；若红点仍在则点击「一键已读」；否则关闭
            mail_title_hit = _match_template(
                frame, Mail.LABEL_MAIL.image, cfg.template_threshold
            )
            if mail_title_hit is not None:
                entered_mail_ui = True
                claim_hit = _match_template(
                    frame, Mail.BTN_CLAIM_ALL.image, cfg.template_threshold
                )
                if claim_hit is not None and claim_clicks < cfg.max_claim_clicks:
                    claim_clicks += 1
                    self.claims_performed += 1
                    if on_status is not None:
                        on_status("点击邮箱「一键领取」...")
                    logger.info("邮箱检测到「一键领取」，点击领取奖励")
                    bot.controller.click(claim_hit[0], Size(44, 48))
                    # 领取后多等一小会儿，方便「获得奖励」或万华牌动画弹出
                    sleep_fn(self._sample_range(cfg.click_delay_range) + 0.20)
                    continue

                # 领取后（或无待领奖励时），若右侧标签红点仍在，则点击「一键已读」清理纯文本未读红点
                if (
                    read_all_clicks < cfg.max_read_all_clicks
                    and has_mailbox_red_dot(frame, min_pixels=cfg.tab_red_dot_min_pixels)
                ):
                    read_all_hit = _match_template(
                        frame,
                        Mail.BTN_READ_ALL.image,
                        cfg.template_threshold,
                        roi=(180, 720, 440, 830),
                    )
                    if read_all_hit is not None:
                        read_all_clicks += 1
                        self.read_all_performed += 1
                        if on_status is not None:
                            on_status("点击邮箱「一键已读」...")
                        logger.info("邮箱红点仍在，点击「一键已读」清除未读提示")
                        bot.controller.click(read_all_hit[0], Size(36, 96))
                        sleep_fn(self._sample_range(cfg.click_delay_range) + 0.15)
                        continue

                close_hit = _match_template(
                    frame, Mail.BTN_CLOSE.image, cfg.template_threshold
                )
                target = close_hit[0] if close_hit is not None else Point(1469, 147)
                logger.info("邮箱无待领奖励，点击关闭返回原界面")
                bot.controller.click(target, Size(36, 36))
                closed_mailbox = True
                sleep_fn(self._sample_range(cfg.click_delay_range))
                continue

            # 4.5 「全部领取」二次确认弹窗 -> 点击「确定」完成领取
            confirm_pt = find_mail_claim_confirm_button(frame)
            if confirm_pt is not None:
                entered_mail_ui = True
                if on_status is not None:
                    on_status("确认领取全部邮件奖励...")
                logger.info("检测到邮件「全部领取」确认弹窗，点击「确定」")
                bot.controller.click(confirm_pt, Size(44, 120))
                sleep_fn(self._sample_range(cfg.click_delay_range) + 0.20)
                continue

            # 5. 已退出邮箱回到原场景（或点击信封未进入邮箱）
            if closed_mailbox or not entered_mail_ui:
                return
            # 刚点完确认弹窗/奖励弹窗/跳过，可能正在切入万华牌动画，最多复检 2 拍再判定退出
            still_mail_flow = False
            for _ in range(2):
                sleep_fn(self._sample_range((0.35, 0.55)))
                frame2 = bot.capturer.capture()
                if (
                    _match_template(frame2, Mail.BTN_WANHUA_SKIP.image, cfg.template_threshold) is not None
                    or _match_template(frame2, Mail.LABEL_WANHUA_RESULT.image, cfg.template_threshold) is not None
                    or _match_template(frame2, Mail.LABEL_REWARD_POPUP.image, cfg.template_threshold) is not None
                    or _match_template(frame2, Mail.LABEL_MAIL.image, cfg.template_threshold) is not None
                    or find_mail_claim_confirm_button(frame2) is not None
                ):
                    still_mail_flow = True
                    break
            if not still_mail_flow:
                return
