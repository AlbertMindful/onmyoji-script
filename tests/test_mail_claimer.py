from __future__ import annotations

import random

import cv2
import numpy as np
import pytest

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
        if img is None and path.startswith("captures/"):
            pytest.skip(f"缺少 {path} 临时截图")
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
        if img is None and path.startswith("captures/"):
            pytest.skip(f"缺少 {path} 临时截图")
        assert img is not None
        assert find_mail_icon_with_red_dot(img) is None, f"{path} 不应误报邮件红点"


def test_mailbox_scene_detected_on_both_unclaimed_and_claimed() -> None:
    """邮箱界面（有无一键领取）均应识别为 Scene.MAIL。"""
    for path in (
        "captures/snap_20261221_165208_897.png",
        "captures/snap_20261221_165234_995.png",
    ):
        frame = cv2.imread(path)
        if frame is None:
            pytest.skip(f"缺少 {path} 临时截图")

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
    if not all(f is not None for f in frames):
        pytest.skip("缺少 captures/ 邮箱连续回放临时截图")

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


def test_has_mailbox_red_dot_on_unread_mail_screenshot() -> None:
    """验证真实邮箱截图（无一键领取但有未读公告红点）的红点识别与清除后不误报。"""
    from onmyoji.tasks.mail import has_mailbox_red_dot
    from onmyoji.types.scene import SceneElement

    mail_frame = cv2.imread("captures/snap_20261227_194952_405.png")
    if mail_frame is None:
        pytest.skip("缺少 captures/snap_20261227_194952_405.png 临时截图")
    assert has_mailbox_red_dot(mail_frame) is True

    # 抹除系统邮件页签右上角红点后应返回 False
    cleared = mail_frame.copy()
    cleared[240:280, 1530:1566] = (40, 40, 40)
    assert has_mailbox_red_dot(cleared) is False

    class _Cap:
        def capture(self) -> np.ndarray:
            return mail_frame

    class _Ctrl:
        def click(self, x: Point, area: Size) -> Point:
            return x

    bot = Bot(_Cap(), _Ctrl())  # type: ignore[arg-type]
    assert bot.detect_current_scene()[0] == Scene.MAIL
    assert bot.exists_scene_element(SceneElement.BTN_MAIL_READ_ALL, screen=mail_frame)


def test_mail_claimer_clicks_read_all_when_red_dot_remains() -> None:
    """打开邮箱后若无一键领取（或领取后仍有未读红点），应点击「一键已读」直到红点消失再关闭。"""
    env_frame = cv2.imread("captures/snap_20261227_195001_902.png")
    mail_unread = cv2.imread("captures/snap_20261227_194952_405.png")
    if env_frame is None or mail_unread is None:
        pytest.skip("缺少 captures/ 邮箱与探索地图临时截图")

    mail_cleared = mail_unread.copy()
    mail_cleared[240:280, 1530:1566] = (40, 40, 40)

    env_cleared = env_frame.copy()
    env_cleared[10:70, 1420:1500] = (30, 30, 30)

    frames = [env_frame, mail_unread, mail_cleared, env_cleared]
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
            first_notice_delay_seconds=(0.0, 0.0),
            quick_notice_probability=1.0,
            check_cooldown_seconds=(200.0, 200.0),
            click_delay_range=(0.0, 0.0),
        ),
        time_fn=lambda: 100.0,
        rng=random.Random(1),
    )

    claimer._run_claim_flow(bot, Point(1455, 38), lambda _: None)
    assert claimer.read_all_performed == 1
    assert step["idx"] == 3
    # 3 次点击：信封 -> 一键已读 -> 邮箱关闭X
    assert len(clicks) == 3
    assert 220 <= clicks[1].x <= 400 and 740 <= clicks[1].y <= 820  # 一键已读
    assert 1430 <= clicks[2].x <= 1510 and 110 <= clicks[2].y <= 185  # 邮箱X

