from __future__ import annotations

import random

import cv2
import numpy as np

from onmyoji.assets.path import AssetsPath
from onmyoji.bot import Bot
from onmyoji.tasks.mail import MailClaimConfig, MailClaimer, find_mail_icon_with_red_dot
from onmyoji.types.scene import Scene
from onmyoji.types.types import Point, Size


def test_find_mail_icon_with_red_dot_across_real_screenshots() -> None:
    """验证多场景下右上角信封红点识别（有红点命中，无红点/弹窗遮罩不误报）。"""
    # 有红点：探索副本、庭院、探索地图
    for path in (
        "captures/snap_20261221_165204_997.png",
        str(AssetsPath.COURTYARD_EXPANDED),
        str(AssetsPath.EXPLORATION_MAP),
    ):
        img = cv2.imread(path)
        assert img is not None
        pt = find_mail_icon_with_red_dot(img)
        assert pt is not None, f"{path} 应检测到邮件红点"
        assert 1400 <= pt.x <= 1500 and 15 <= pt.y <= 70

    # 无红点或弹窗遮罩变暗：不应误触发
    for path in (
        "captures/snap_20261220_205730_285.png",
        "captures/snap_20261221_165208_897.png",
        "captures/snap_20261221_161432_728.png",
        "captures/snap_20261221_165234_995.png",
    ):
        img = cv2.imread(path)
        assert img is not None
        assert find_mail_icon_with_red_dot(img) is None, f"{path} 不应误报邮件红点"


def test_mailbox_scene_detected_on_both_unclaimed_and_claimed() -> None:
    """邮箱界面（有无一键领取）均应识别为 Scene.MAIL。"""
    for path in (
        "captures/snap_20261221_165208_897.png",
        "captures/snap_20261221_165234_995.png",
    ):
        frame = cv2.imread(path)
        assert frame is not None

        class _Cap:
            def capture(self) -> np.ndarray:
                return frame

        class _Ctrl:
            def click(self, x: Point, area: Size) -> Point:
                return x

        bot = Bot(_Cap(), _Ctrl())  # type: ignore[arg-type]
        assert bot.detect_current_scene()[0] == Scene.MAIL


def test_mail_claimer_full_flow_with_wanhua_and_human_delay() -> None:
    """用 6 张真实连续截图完整回放：拟人延迟 -> 点信封 -> 一键领取 -> 关奖励 -> 跳过万华牌 -> 关万华牌 -> 关邮箱 -> 冷却。"""
    frames = [
        cv2.imread("captures/snap_20261221_165204_997.png"),  # 0: 原场景（有红点）
        cv2.imread("captures/snap_20261221_165208_897.png"),  # 1: 邮箱（有一键领取）
        cv2.imread("captures/snap_20261221_165214_749.png"),  # 2: 获得奖励弹窗
        cv2.imread("captures/snap_20261221_165224_047.png"),  # 3: 开启万华牌（有跳过）
        cv2.imread("captures/snap_20261221_165229_911.png"),  # 4: 获得万华牌（有X）
        cv2.imread("captures/snap_20261221_165234_995.png"),  # 5: 领完回到邮箱（无一键领取）
        cv2.imread("captures/snap_20261220_205730_285.png"),  # 6: 关闭邮箱回到无红点探索副本
    ]
    assert all(f is not None for f in frames)

    clock = {"t": 0.0}
    step = {"idx": 0}
    clicks: list[Point] = []

    class _SeqCap:
        def capture(self) -> np.ndarray:
            return frames[step["idx"]]

    class _SeqCtrl:
        def click(self, x: Point, area: Size) -> Point:
            clicks.append(x)
            if step["idx"] < len(frames) - 1:
                step["idx"] += 1
            return x

    bot = Bot(_SeqCap(), _SeqCtrl())  # type: ignore[arg-type]
    claimer = MailClaimer(
        MailClaimConfig(
            first_notice_delay_seconds=(30.0, 30.0),
            quick_notice_probability=0.0,
            check_cooldown_seconds=(200.0, 200.0),
            click_delay_range=(0.0, 0.0),
        ),
        time_fn=lambda: clock["t"],
        rng=random.Random(7),
    )

    # 首次发现红点：模拟人类不会立刻点开
    assert claimer.maybe_claim(bot, frames[0], lambda _: None) is False
    assert len(clicks) == 0

    # 过了 15s 仍在延迟窗口内，不点开
    clock["t"] = 15.0
    assert claimer.maybe_claim(bot, frames[0], lambda _: None) is False
    assert len(clicks) == 0

    # 满 30s 后顺手点开并完成整套流程
    clock["t"] = 31.0
    assert claimer.maybe_claim(bot, frames[0], lambda _: None) is True
    assert step["idx"] == 6
    assert claimer.claims_performed == 1
    assert claimer.wanhua_opened == 1
    # 6 次关键点击：信封 -> 一键领取 -> 奖励弹窗外 -> 跳过 -> 万华牌关闭X -> 邮箱关闭X
    assert len(clicks) == 6
    assert 1430 <= clicks[0].x <= 1480 and 15 <= clicks[0].y <= 60  # 信封
    assert 90 <= clicks[1].x <= 190 and 710 <= clicks[1].y <= 810   # 一键领取
    assert 1440 <= clicks[3].x <= 1560 and 35 <= clicks[3].y <= 95  # 跳过
    assert 1445 <= clicks[4].x <= 1515 and 50 <= clicks[4].y <= 115  # 万华牌X
    assert 1430 <= clicks[5].x <= 1510 and 110 <= clicks[5].y <= 185  # 邮箱X

    # 领取后进入 200s 冷却，即使再次看到红点也不会立刻重开
    clock["t"] = 100.0
    assert claimer.maybe_claim(bot, frames[0], lambda _: None) is False
