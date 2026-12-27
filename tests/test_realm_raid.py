from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Optional

import cv2
import numpy as np
import pytest

from onmyoji.assets.path import AssetsPath
from onmyoji.bot import Bot
from onmyoji.exceptions import TemplateNotExistedError
from onmyoji.tasks import (
    ExplorationStats,
    RealmRaidConfig,
    RealmRaidRunner,
    RealmRaidStats,
    RealmRaidStopReason,
    RealmTarget,
    StopReason,
    parse_realm_tickets,
    scan_realm_targets,
)
from onmyoji.types.scene import Scene, SceneElement
from onmyoji.types.types import Point, Size


class FakeController:
    def __init__(self) -> None:
        self.clicks: list[tuple[Point, Size]] = []

    def click(self, x: Point, clickable_area: Size) -> Point:
        self.clicks.append((x, clickable_area))
        return x


class FakeCapturer:
    def __init__(self, image: np.ndarray) -> None:
        self._image = image

    def capture(self) -> np.ndarray:
        return self._image


class FakeRealmBot:
    def __init__(self) -> None:
        self.controller = FakeController()
        self.capturer = FakeCapturer(np.zeros((900, 1600, 3), dtype=np.uint8))
        self.scene_queue: list[Scene] = []
        self.current_scene: Scene = Scene.REALM_RAID
        self.ticket_text: Optional[str] = "30/30"
        self.refresh_text: Optional[str] = "刷新"
        self.prepare_available: list[bool] = []
        self.auto_texts: list[Optional[str]] = []
        self.clicked_elements: list[tuple[SceneElement, Optional[str]]] = []
        self.navigated_to: list[Scene] = []

    def detect_current_scene(self) -> tuple[Scene, np.ndarray]:
        if self.scene_queue:
            self.current_scene = self.scene_queue.pop(0)
        return self.current_scene, self.capturer.capture()

    def navigate_to(self, target: Scene) -> None:
        self.navigated_to.append(target)
        self.current_scene = target

    def click_scene_element(
        self,
        element: SceneElement,
        text: Optional[str] = None,
        is_precise: bool = True,
    ) -> Point:
        self.clicked_elements.append((element, text))
        return Point(100, 100)

    def wait_and_click_scene_element(
        self,
        element: SceneElement,
        timeout: float = 10.0,
        interval: float = 0.5,
    ) -> Point:
        self.clicked_elements.append((element, None))
        return Point(480, 480)

    def exists_scene_element(
        self,
        element: SceneElement,
        text: Optional[str] = None,
        is_precise: bool = True,
    ) -> bool:
        if element == SceneElement.OCR_BATTLE_PREPARE:
            return (
                self.prepare_available.pop(0)
                if self.prepare_available
                else False
            )
        return False

    def get_current_text_on_scene_element(
        self, element: SceneElement
    ) -> Optional[str]:
        if element == SceneElement.OCR_REALM_RAID_TICKET:
            return self.ticket_text
        if element == SceneElement.OCR_REALM_REFRESH_TEXT:
            return self.refresh_text
        if element == SceneElement.OCR_BATTLE_AUTO:
            return self.auto_texts.pop(0) if self.auto_texts else None
        return None


def _fast_realm_config(**overrides) -> RealmRaidConfig:
    base = dict(
        action_delay_range=(0.0, 0.0),
        settle_delay_range=(0.0, 0.0),
        poll_interval=0.0,
        retry_delay=0.0,
        scene_wait_timeout=0.0,
        battle_enter_timeout=0.0,
        settlement_idle_ticks=1,
    )
    base.update(overrides)
    return RealmRaidConfig(**base)


def test_real_realm_screenshot_detection_tickets_and_grid() -> None:
    """用原生结界突破截图验证场景识别、顶部 30/30 突破券与九宫格 3 破 6 未破识别。"""
    img = cv2.imread(str(AssetsPath.REALM))
    assert img is not None

    bot = Bot(FakeCapturer(img), FakeController())  # type: ignore[arg-type]
    detected, _ = bot.detect_current_scene()
    assert detected == Scene.REALM_RAID

    ticket_text = bot.get_current_text_on_scene_element(
        SceneElement.OCR_REALM_RAID_TICKET
    )
    assert parse_realm_tickets(ticket_text) == (30, 30)

    targets = scan_realm_targets(img)
    assert len(targets) == 9
    unbroken = [t.slot for t in targets if not t.is_broken]
    broken = [t.slot for t in targets if t.is_broken]
    assert broken == [(0, 0), (0, 1), (1, 1)]
    assert unbroken == [(0, 2), (1, 0), (1, 2), (2, 0), (2, 1), (2, 2)]


def test_realm_raid_attacks_unbroken_target_and_counts_win() -> None:
    bot = FakeRealmBot()
    bot.scene_queue = [
        Scene.REALM_RAID,  # 初始主循环
        Scene.UNKNOWN,     # _attack_target 确认离开结界突破
        Scene.UNKNOWN,     # 战斗准备
        Scene.UNKNOWN,     # 战斗自动
        Scene.UNKNOWN,     # 结算
        Scene.REALM_RAID,  # 回到结界突破
        Scene.REALM_RAID,  # 战后复检该格是否已破
        Scene.REALM_RAID,  # 下一轮达到 max_battles=1 停止
    ]
    bot.prepare_available = [True, False, False]
    bot.auto_texts = ["自动", None]

    # 战前 (0,0) 未破，战后 (0,0) 已破
    scan_results = [
        [RealmTarget(0, 0, Point(387, 256), is_broken=False)],
        [RealmTarget(0, 0, Point(387, 256), is_broken=True)],
    ]
    runner = RealmRaidRunner(
        bot,  # type: ignore[arg-type]
        _fast_realm_config(max_battles=1),
        sleep_fn=lambda _: None,
        target_scanner=lambda _: scan_results.pop(0),
    )

    stats = runner.run()
    assert stats.battles_attempted == 1
    assert stats.battles_won == 1
    assert stats.battles_lost == 0
    assert stats.stop_reason == RealmRaidStopReason.MAX_BATTLES_REACHED
    assert (SceneElement.BTN_REALM_ATTACK, None) in bot.clicked_elements
    assert (SceneElement.OCR_BATTLE_PREPARE, "准备") in bot.clicked_elements


def test_realm_raid_retries_same_target_twice_then_refreshes() -> None:
    """验证打同一个玩家最多试 2 次，第 2 次仍未打过时主动刷新结界列表。"""
    bot = FakeRealmBot()
    bot.scene_queue = [
        Scene.REALM_RAID,  # 第1次主循环
        Scene.UNKNOWN,     # 第1次 _attack_target 离开面板
        Scene.REALM_RAID,  # 第1次 _handle_battle 返回面板
        Scene.REALM_RAID,  # 第1次战后复检（未破 -> 重试同一玩家）
        Scene.REALM_RAID,  # 第2次主循环
        Scene.UNKNOWN,     # 第2次 _attack_target 离开面板
        Scene.REALM_RAID,  # 第2次 _handle_battle 返回面板
        Scene.REALM_RAID,  # 第2次战后复检（仍未破 -> 触发刷新）
        Scene.REALM_RAID,  # _try_refresh 刷新后等待面板
        Scene.REALM_RAID,  # 达到 max_battles=2 停止
    ]

    unbroken_pair = [
        RealmTarget(0, 0, Point(387, 256), is_broken=False),
        RealmTarget(1, 0, Point(387, 422), is_broken=False),
    ]
    runner = RealmRaidRunner(
        bot,  # type: ignore[arg-type]
        _fast_realm_config(
            max_battles=2,
            max_attempts_per_target=2,
            refresh_on_target_failed=True,
            auto_refresh=True,
        ),
        sleep_fn=lambda _: None,
        target_scanner=lambda _: list(unbroken_pair),
    )

    stats = runner.run()
    assert stats.battles_attempted == 2
    assert stats.battles_lost == 2
    assert stats.battles_won == 0
    assert stats.refreshes == 1
    # 两次都应点在同一个玩家 (0,0) 右侧安全区（避开左侧头像），且第2次失败后触发了刷新按钮
    from onmyoji.tasks.realm_raid import _CARD_CLICK_OFFSET_X
    c0 = Point(387 + _CARD_CLICK_OFFSET_X, 256)
    c1 = Point(387 + _CARD_CLICK_OFFSET_X, 422)
    target_clicks = [pt for pt, _ in bot.controller.clicks if pt in (c0, c1)]
    assert target_clicks == [c0, c0]
    assert (SceneElement.BTN_REALM_REFRESH, None) in bot.clicked_elements


def test_realm_raid_full_round_detects_auto_refresh_after_ninth_win() -> None:
    """验证打完当页第 9 个目标后游戏自动刷新为全新 9 格时，正确计胜并结束该轮。"""
    bot = FakeRealmBot()
    bot.scene_queue = [
        Scene.REALM_RAID,  # 主循环（8 破 1 未破）
        Scene.UNKNOWN,     # _attack_target 离开面板
        Scene.REALM_RAID,  # _handle_battle 返回面板
        Scene.REALM_RAID,  # 战后复检（游戏已自动刷新为 0 破 9 未破）
        Scene.REALM_RAID,  # 下一轮检查 rounds_done >= max_rounds=1 停止
    ]

    eight_broken = [
        RealmTarget(r, c, Point(387 + c * 412, 256 + r * 166), is_broken=not (r == 2 and c == 2))
        for r in range(3)
        for c in range(3)
    ]
    fresh_board = [
        RealmTarget(r, c, Point(387 + c * 412, 256 + r * 166), is_broken=False)
        for r in range(3)
        for c in range(3)
    ]
    scans = [eight_broken, fresh_board]
    runner = RealmRaidRunner(
        bot,  # type: ignore[arg-type]
        _fast_realm_config(max_rounds=1, max_battles=0),
        sleep_fn=lambda _: None,
        target_scanner=lambda _: scans.pop(0),
    )

    stats = runner.run()
    assert stats.battles_attempted == 1
    assert stats.battles_won == 1
    assert stats.battles_lost == 0
    assert stats.refreshes == 1
    assert stats.stop_reason == RealmRaidStopReason.MAX_ROUNDS_REACHED


def test_realm_raid_stops_on_no_tickets() -> None:
    bot = FakeRealmBot()
    bot.ticket_text = "0/30"

    runner = RealmRaidRunner(
        bot,  # type: ignore[arg-type]
        _fast_realm_config(min_tickets=1),
        sleep_fn=lambda _: None,
    )
    stats = runner.run()
    assert stats.stop_reason == RealmRaidStopReason.NO_TICKETS
    assert stats.last_tickets == (0, 30)
    assert stats.battles_attempted == 0


def test_realm_raid_refreshes_when_all_broken_or_stops_on_cooldown() -> None:
    bot = FakeRealmBot()
    bot.refresh_text = "刷新 04:50"
    all_broken = [RealmTarget(0, 0, Point(387, 256), is_broken=True)]

    runner = RealmRaidRunner(
        bot,  # type: ignore[arg-type]
        _fast_realm_config(auto_refresh=True),
        sleep_fn=lambda _: None,
        target_scanner=lambda _: all_broken,
    )
    stats = runner.run()
    assert stats.stop_reason == RealmRaidStopReason.REFRESH_ON_COOLDOWN


def test_demo_daily_routine_end_to_end_order() -> None:
    """验证 demo 脚本完整顺序：TitleScreen -> Courtyard -> ExplorationMap -> 探索2轮 -> RealmRaid 1次 -> Courtyard。"""
    demo_path = Path(__file__).resolve().parents[1] / "scripts" / "demo_daily_routine.py"
    spec = importlib.util.spec_from_file_location("demo_daily_routine", demo_path)
    assert spec and spec.loader
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)

    bot = FakeRealmBot()
    bot.current_scene = Scene.TITLE_SCREEN

    captured_configs: dict[str, object] = {}

    class StubExploreRunner:
        def __init__(self, b, cfg) -> None:
            captured_configs["explore"] = cfg

        def run(self) -> ExplorationStats:
            return ExplorationStats(
                chapters_completed=2,
                battles_completed=8,
                stamina_consumed=24,
                stop_reason=StopReason.MAX_CHAPTERS_REACHED,
            )

    class StubRealmRunner:
        def __init__(self, b, cfg) -> None:
            captured_configs["realm"] = cfg

        def run(self) -> RealmRaidStats:
            return RealmRaidStats(
                battles_attempted=1,
                battles_won=1,
                last_tickets=(29, 30),
                stop_reason=RealmRaidStopReason.MAX_BATTLES_REACHED,
            )

    explore_stats, realm_stats = demo.run_demo_routine(
        bot,  # type: ignore[arg-type]
        explore_runner_factory=StubExploreRunner,
        realm_runner_factory=StubRealmRunner,
    )

    assert bot.navigated_to == [
        Scene.COURTYARD,
        Scene.EXPLORATION_MAP,
        Scene.REALM_RAID,
        Scene.COURTYARD,
    ]
    assert captured_configs["explore"].max_chapters == 2  # type: ignore[attr-defined]
    assert captured_configs["realm"].max_rounds == 1  # type: ignore[attr-defined]
    assert captured_configs["realm"].max_attempts_per_target == 2  # type: ignore[attr-defined]
    assert explore_stats.chapters_completed == 2
    assert realm_stats.battles_attempted == 1


def test_realm_raid_retries_slow_attack_popup_and_waits_through_unknown() -> None:
    """验证结界突破在弱网下经历过场 UNKNOWN 与首次进攻弹窗超时后，能自动重试成功。"""
    bot = FakeRealmBot()
    bot.scene_queue = [
        Scene.UNKNOWN,     # 进入面板加载中
        Scene.REALM_RAID,  # 加载完成
        Scene.UNKNOWN,     # 第2次重试点击进攻后进入战斗
        Scene.REALM_RAID,  # 战斗返回面板
        Scene.REALM_RAID,  # 复检已破
        Scene.REALM_RAID,  # 达到 max_battles=1 停止
    ]
    popup_calls = {"n": 0}

    def flaky_wait_click(element: SceneElement, timeout: float = 10.0, interval: float = 0.5) -> Point:
        popup_calls["n"] += 1
        if popup_calls["n"] == 1:
            raise TimeoutError
        bot.clicked_elements.append((element, None))
        return Point(480, 480)

    bot.wait_and_click_scene_element = flaky_wait_click  # type: ignore[method-assign]
    scan_results = [
        [RealmTarget(0, 0, Point(387, 256), is_broken=False)],
        [RealmTarget(0, 0, Point(387, 256), is_broken=True)],
    ]
    clock = {"t": 0.0}

    def fake_time() -> float:
        clock["t"] += 0.1
        return clock["t"]

    runner = RealmRaidRunner(
        bot,  # type: ignore[arg-type]
        _fast_realm_config(max_battles=1, action_retries=3, scene_wait_timeout=5.0),
        sleep_fn=lambda _: None,
        time_fn=fake_time,
        target_scanner=lambda _: scan_results.pop(0),
    )
    stats = runner.run()
    assert popup_calls["n"] == 2
    assert stats.battles_won == 1
    assert stats.stop_reason == RealmRaidStopReason.MAX_BATTLES_REACHED


def test_demo_navigate_with_retry_recovers_from_network_lag() -> None:
    """验证 demo 脚本的导航封装在慢网抛出 TargetNotNavigatedError 时自动重试并成功。"""
    from onmyoji.exceptions import TargetNotNavigatedError

    demo_path = Path(__file__).resolve().parents[1] / "scripts" / "demo_daily_routine.py"
    spec = importlib.util.spec_from_file_location("demo_daily_routine", demo_path)
    assert spec and spec.loader
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)

    bot = FakeRealmBot()
    bot.current_scene = Scene.COURTYARD
    attempts = {"n": 0}

    def flaky_nav(target: Scene) -> None:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise TargetNotNavigatedError
        bot.navigated_to.append(target)
        bot.current_scene = target

    bot.navigate_to = flaky_nav  # type: ignore[method-assign]
    demo.navigate_with_retry(
        bot,  # type: ignore[arg-type]
        Scene.EXPLORATION_MAP,
        retries=4,
        retry_delay=0.0,
        sleep_fn=lambda _: None,
    )
    assert attempts["n"] == 3
    assert bot.current_scene == Scene.EXPLORATION_MAP


def test_detect_realm_reward_popup_on_real_screenshot() -> None:
    """用原生截图验证 3/6/9 胜阶段奖励弹窗识别准确且不会在正常结界界面误触发。"""
    from onmyoji.tasks.realm_raid import detect_realm_reward_popup

    reward_path = (
        Path(__file__).resolve().parents[1]
        / "captures"
        / "snap_20261221_121319_866.png"
    )
    if reward_path.exists():
        reward_img = cv2.imread(str(reward_path))
        assert reward_img is not None
        assert detect_realm_reward_popup(reward_img) is True

    normal_img = cv2.imread(str(AssetsPath.REALM))
    assert normal_img is not None
    assert detect_realm_reward_popup(normal_img) is False


def test_realm_raid_dismisses_milestone_reward_popup_before_scanning() -> None:
    """验证 3/6/9 胜弹出奖励窗口（含道具说明浮窗需连点两次）时，自动点击底部安全区关闭后再扫描进攻。"""
    reward_path = (
        Path(__file__).resolve().parents[1]
        / "captures"
        / "snap_20261221_121319_866.png"
    )
    reward_img = cv2.imread(str(reward_path))
    if reward_img is None:
        pytest.skip("缺少 captures/snap_20261221_121319_866.png 临时截图")
    clean_img = np.zeros((900, 1600, 3), dtype=np.uint8)

    bot = FakeRealmBot()
    frames = [reward_img, reward_img, clean_img]

    def scripted_detect() -> tuple[Scene, np.ndarray]:
        img = frames.pop(0) if frames else clean_img
        return Scene.REALM_RAID, img

    bot.detect_current_scene = scripted_detect  # type: ignore[method-assign]
    bot.ticket_text = "0/30"

    runner = RealmRaidRunner(
        bot,  # type: ignore[arg-type]
        _fast_realm_config(min_tickets=1),
        sleep_fn=lambda _: None,
    )
    stats = runner.run()
    assert stats.stop_reason == RealmRaidStopReason.NO_TICKETS
    assert len(bot.controller.clicks) == 2
    assert all(pt.y >= 840 for pt, _ in bot.controller.clicks)


def test_real_realm_screenshot_detects_unlocked_team_icon() -> None:
    """用原生结界突破截图验证未固定阵容锁图标能精准匹配且不会在探索界面误报。"""
    realm_img = cv2.imread(str(AssetsPath.REALM))
    stage_img = cv2.imread(str(AssetsPath.EXPLORATION_STAGE))
    assert realm_img is not None and stage_img is not None

    bot_realm = Bot(FakeCapturer(realm_img), FakeController())  # type: ignore[arg-type]
    assert bot_realm.exists_scene_element(
        SceneElement.ICON_REALM_TEAM_UNLOCKED, screen=realm_img
    ) is True

    bot_stage = Bot(FakeCapturer(stage_img), FakeController())  # type: ignore[arg-type]
    assert bot_stage.exists_scene_element(
        SceneElement.ICON_REALM_TEAM_UNLOCKED, screen=stage_img
    ) is False


def test_realm_raid_locks_team_before_attacking() -> None:
    """进入结界突破检测到未固定阵容时，先点击锁图标开启固定阵容，再进攻目标。"""
    bot = FakeRealmBot()
    bot.scene_queue = [
        Scene.REALM_RAID,  # 主循环进入
        Scene.REALM_RAID,  # 点击锁图标后复检（已锁定）
        Scene.UNKNOWN,     # _attack_target 离开面板进入战斗
        Scene.REALM_RAID,  # _handle_battle 结束返回面板
        Scene.REALM_RAID,  # 战后复检该格已破
        Scene.REALM_RAID,  # 下一轮达到 max_battles=1 停止
    ]
    team_locked = {"locked": False}
    events: list[str] = []

    orig_exists = bot.exists_scene_element
    orig_click_elem = bot.click_scene_element
    orig_wait_click = bot.wait_and_click_scene_element

    def custom_exists(element: SceneElement, text=None, is_precise: bool = True) -> bool:
        if element == SceneElement.ICON_REALM_TEAM_UNLOCKED:
            return not team_locked["locked"]
        return orig_exists(element, text=text, is_precise=is_precise)

    def custom_click_elem(element: SceneElement, text=None, is_precise: bool = True) -> Point:
        if element == SceneElement.ICON_REALM_TEAM_UNLOCKED:
            team_locked["locked"] = True
            events.append("lock_team")
        return orig_click_elem(element, text=text, is_precise=is_precise)

    def custom_wait_click(element: SceneElement, timeout: float = 10.0, interval: float = 0.5) -> Point:
        if element == SceneElement.BTN_REALM_ATTACK:
            events.append("attack")
        return orig_wait_click(element, timeout=timeout, interval=interval)

    bot.exists_scene_element = custom_exists  # type: ignore[method-assign]
    bot.click_scene_element = custom_click_elem  # type: ignore[method-assign]
    bot.wait_and_click_scene_element = custom_wait_click  # type: ignore[method-assign]

    scan_results = [
        [RealmTarget(0, 0, Point(387, 256), is_broken=False)],
        [RealmTarget(0, 0, Point(387, 256), is_broken=True)],
    ]
    runner = RealmRaidRunner(
        bot,  # type: ignore[arg-type]
        _fast_realm_config(max_battles=1, ensure_team_locked=True),
        sleep_fn=lambda _: None,
        target_scanner=lambda _: scan_results.pop(0),
    )

    stats = runner.run()
    assert stats.battles_won == 1
    assert team_locked["locked"] is True
    assert events == ["lock_team", "attack"]


def test_realm_raid_skips_team_lock_when_disabled() -> None:
    """配置 ensure_team_locked=False 时不点击结界突破固定阵容锁图标。"""
    bot = FakeRealmBot()
    bot.scene_queue = [
        Scene.REALM_RAID,
        Scene.UNKNOWN,
        Scene.REALM_RAID,
        Scene.REALM_RAID,
        Scene.REALM_RAID,
    ]
    bot.exists_scene_element = (  # type: ignore[method-assign]
        lambda elem, text=None, is_precise=True: elem
        == SceneElement.ICON_REALM_TEAM_UNLOCKED
    )
    scan_results = [
        [RealmTarget(0, 0, Point(387, 256), is_broken=False)],
        [RealmTarget(0, 0, Point(387, 256), is_broken=True)],
    ]
    runner = RealmRaidRunner(
        bot,  # type: ignore[arg-type]
        _fast_realm_config(max_battles=1, ensure_team_locked=False),
        sleep_fn=lambda _: None,
        target_scanner=lambda _: scan_results.pop(0),
    )

    stats = runner.run()
    assert stats.battles_won == 1
    assert all(
        elem != SceneElement.ICON_REALM_TEAM_UNLOCKED
        for elem, _ in bot.clicked_elements
    )


def test_realm_raid_skips_failed_target_on_cooldown_then_refreshes_when_ready() -> None:
    """打不过且刷新冷却中时，先跳过该目标继续打当页能打的；打完后若可刷新，刷新继续打。"""
    bot = FakeRealmBot()
    # 初始刷新冷却中；打完 (0,1) 后冷却结束变为“刷新”
    refresh_texts = ["00:45", "刷新"]
    orig_get_text = bot.get_current_text_on_scene_element

    def scripted_get_text(element: SceneElement) -> Optional[str]:
        if element == SceneElement.OCR_REALM_REFRESH_TEXT:
            return refresh_texts.pop(0) if refresh_texts else "刷新"
        return orig_get_text(element)

    bot.get_current_text_on_scene_element = scripted_get_text  # type: ignore[method-assign]

    p0 = Point(387, 256)
    p1 = Point(799, 256)
    p_new = Point(387, 422)

    bot.scene_queue = [
        Scene.REALM_RAID,  # 第1把：打 (0,0) -> 败（冷却中，跳过）
        Scene.UNKNOWN,
        Scene.REALM_RAID,
        Scene.REALM_RAID,
        Scene.REALM_RAID,  # 第2把：打 (0,1) -> 胜
        Scene.UNKNOWN,
        Scene.REALM_RAID,
        Scene.REALM_RAID,
        Scene.REALM_RAID,  # 当页已无其他可打目标 -> 此时可刷新 -> 刷新成功
        Scene.REALM_RAID,  # _try_refresh 等待面板
        Scene.REALM_RAID,  # 第3把：新页打 (1,0) -> 胜
        Scene.UNKNOWN,
        Scene.REALM_RAID,
        Scene.REALM_RAID,
        Scene.REALM_RAID,  # 达到 max_battles=3 停止
    ]

    board_initial = [
        RealmTarget(0, 0, p0, is_broken=False),
        RealmTarget(0, 1, p1, is_broken=False),
    ]
    board_p1_broken = [
        RealmTarget(0, 0, p0, is_broken=False),
        RealmTarget(0, 1, p1, is_broken=True),
    ]
    board_refreshed = [
        RealmTarget(1, 0, p_new, is_broken=False),
    ]
    board_refreshed_broken = [
        RealmTarget(1, 0, p_new, is_broken=True),
    ]
    scans = [
        board_initial,           # 第1把前
        board_initial,           # 第1把后（(0,0) 未破 -> 尝试刷新失败 -> 跳过）
        board_initial,           # 第2把前（跳过 (0,0)，选 (0,1)）
        board_p1_broken,         # 第2把后（(0,1) 已破）
        board_p1_broken,         # 当页无可用目标 -> 刷新成功
        board_refreshed,         # 第3把前（新页 (1,0)）
        board_refreshed_broken,  # 第3把后（(1,0) 已破）
    ]

    runner = RealmRaidRunner(
        bot,  # type: ignore[arg-type]
        _fast_realm_config(
            max_battles=3,
            max_attempts_per_target=1,
            refresh_on_target_failed=True,
            auto_refresh=True,
            skip_failed_targets=True,
        ),
        sleep_fn=lambda _: None,
        target_scanner=lambda _: scans.pop(0),
    )

    stats = runner.run()
    assert stats.battles_attempted == 3
    assert stats.battles_lost == 1
    assert stats.battles_won == 2
    assert stats.refreshes == 1
    assert stats.stop_reason == RealmRaidStopReason.MAX_BATTLES_REACHED
    from onmyoji.tasks.realm_raid import _CARD_CLICK_OFFSET_X
    c0 = Point(p0.x + _CARD_CLICK_OFFSET_X, p0.y)
    c1 = Point(p1.x + _CARD_CLICK_OFFSET_X, p1.y)
    c_new = Point(p_new.x + _CARD_CLICK_OFFSET_X, p_new.y)
    target_clicks = [pt for pt, _ in bot.controller.clicks if pt in (c0, c1, c_new)]
    assert target_clicks == [c0, c1, c_new]


def test_realm_raid_skips_failed_target_beats_rest_then_stops_if_still_on_cooldown() -> None:
    """打不过且刷新冷却中时，先把当页其余能打的打完；若仍处于刷新冷却才停止切下一任务。"""
    bot = FakeRealmBot()
    bot.refresh_text = "02:30"

    p0 = Point(387, 256)
    p1 = Point(799, 256)

    bot.scene_queue = [
        Scene.REALM_RAID,  # 第1把：打 (0,0) -> 败（冷却中，跳过）
        Scene.UNKNOWN,
        Scene.REALM_RAID,
        Scene.REALM_RAID,
        Scene.REALM_RAID,  # 第2把：打 (0,1) -> 胜
        Scene.UNKNOWN,
        Scene.REALM_RAID,
        Scene.REALM_RAID,
        Scene.REALM_RAID,  # 当页已无其他可打目标 -> 刷新仍冷却 -> 停止
    ]

    board_initial = [
        RealmTarget(0, 0, p0, is_broken=False),
        RealmTarget(0, 1, p1, is_broken=False),
    ]
    board_p1_broken = [
        RealmTarget(0, 0, p0, is_broken=False),
        RealmTarget(0, 1, p1, is_broken=True),
    ]
    scans = [
        board_initial,
        board_initial,
        board_initial,
        board_p1_broken,
        board_p1_broken,
    ]

    runner = RealmRaidRunner(
        bot,  # type: ignore[arg-type]
        _fast_realm_config(
            max_battles=0,
            max_attempts_per_target=1,
            refresh_on_target_failed=True,
            auto_refresh=True,
            skip_failed_targets=True,
        ),
        sleep_fn=lambda _: None,
        target_scanner=lambda _: scans.pop(0),
    )

    stats = runner.run()
    assert stats.battles_attempted == 2
    assert stats.battles_lost == 1
    assert stats.battles_won == 1
    assert stats.refreshes == 0
    assert stats.stop_reason == RealmRaidStopReason.REFRESH_ON_COOLDOWN
    from onmyoji.tasks.realm_raid import _CARD_CLICK_OFFSET_X
    c0 = Point(p0.x + _CARD_CLICK_OFFSET_X, p0.y)
    c1 = Point(p1.x + _CARD_CLICK_OFFSET_X, p1.y)
    target_clicks = [pt for pt, _ in bot.controller.clicks if pt in (c0, c1)]
    assert target_clicks == [c0, c1]




def test_realm_raid_dismisses_player_profile_popup_on_unknown_scene(monkeypatch) -> None:
    """误点头像弹出玩家个人主页时，应识别并点击弹窗外侧空白处关闭恢复至结界突破。"""
    import onmyoji.tasks.realm_raid as rr

    bot = FakeRealmBot()
    bot.scene_queue = [
        Scene.UNKNOWN,     # 初始处于个人主页弹窗
        Scene.REALM_RAID,  # 点击空白处后恢复到结界突破
    ]
    profile_calls = {"n": 0}

    def fake_detect_profile(_screen) -> bool:
        profile_calls["n"] += 1
        return profile_calls["n"] == 1

    monkeypatch.setattr(rr, "detect_player_profile_popup", fake_detect_profile)

    runner = RealmRaidRunner(
        bot,  # type: ignore[arg-type]
        _fast_realm_config(),
        sleep_fn=lambda _: None,
    )
    scene, _ = runner._wait_for_realm_scene(timeout=2.0)
    assert scene == Scene.REALM_RAID
    dismiss_points = {pt for pt, _ in rr._PROFILE_DISMISS_ZONES}
    assert any(pt in dismiss_points for pt, _ in bot.controller.clicks)


def test_bot_recover_from_unknown_scene_clicks_exit_button_and_blank_fallback() -> None:
    """Bot.recover_from_unknown_scene 应优先点退出按钮，未匹配时点空白处关闭浮窗。"""
    from unittest.mock import MagicMock
    from onmyoji.bot import Bot

    bot = object.__new__(Bot)
    bot.controller = MagicMock()

    dummy_frame = np.zeros((900, 1600, 3), dtype=np.uint8)
    bot.detect_current_scene = MagicMock(
        side_effect=[
            (Scene.UNKNOWN, dummy_frame),
            (Scene.COURTYARD, dummy_frame),
        ]
    )
    bot._find_unknown_exit_button = MagicMock(
        return_value=(SceneElement.BTN_RETURN, Point(50, 50), Size(40, 40))
    )
    res = bot.recover_from_unknown_scene(max_steps=3, step_delay=0.0)
    assert res == Scene.COURTYARD
    bot.controller.click.assert_called_once_with(Point(50, 50), Size(40, 40))

    bot.controller.reset_mock()
    bot.detect_current_scene = MagicMock(
        side_effect=[
            (Scene.UNKNOWN, dummy_frame),
            (Scene.REALM_RAID, dummy_frame),
        ]
    )
    bot._find_unknown_exit_button = MagicMock(return_value=None)
    res2 = bot.recover_from_unknown_scene(max_steps=3, step_delay=0.0)
    assert res2 == Scene.REALM_RAID
    bot.controller.click.assert_called_once_with(
        Bot._UNKNOWN_BLANK_DISMISS_ZONES[0][0],
        Bot._UNKNOWN_BLANK_DISMISS_ZONES[0][1],
    )


def test_bot_click_scene_element_single_capture() -> None:
    """click_scene_element 未传入 screen 时应复用 wait_for_reconnect 截图，仅截屏 1 次。"""
    from unittest.mock import MagicMock
    from onmyoji.bot import Bot

    bot = object.__new__(Bot)
    dummy = np.zeros((900, 1600, 3), dtype=np.uint8)
    bot.capturer = MagicMock()
    bot.capturer.capture.return_value = dummy
    bot.controller = MagicMock()
    bot.controller.click.return_value = Point(100, 100)
    bot.wait_for_reconnect = MagicMock(return_value=(False, dummy))
    bot._click_template = MagicMock(return_value=Point(100, 100))

    pt = bot.click_scene_element(SceneElement.BTN_RETURN)
    assert pt == Point(100, 100)
    bot.wait_for_reconnect.assert_called_once_with()
    assert bot._click_template.call_args.kwargs["screen"] is dummy
    bot.capturer.capture.assert_not_called()


def test_bot_wait_for_navigation_step_accepts_skipped_scene() -> None:
    """导航路径跳过中间节点（如御魂详情直接退回探索地图）时应立即接续而非空等超时。"""
    from unittest.mock import MagicMock
    from onmyoji.bot import Bot

    bot = object.__new__(Bot)
    dummy = np.zeros((900, 1600, 3), dtype=np.uint8)
    t = [0.0]
    bot._now = lambda: t[0]
    bot._sleep = lambda s: t.__setitem__(0, t[0] + s)
    bot.detect_current_scene = MagicMock(
        return_value=(Scene.EXPLORATION_MAP, dummy)
    )

    reached, _ = bot._wait_for_navigation_step(
        Scene.SOUL_ZONE,
        start_scene=Scene.SOUL_ZONE_DETAIL,
        acceptable_ahead=(Scene.SOUL_ZONE, Scene.EXPLORATION_MAP, Scene.COURTYARD),
        timeout=6.5,
        interval=0.1,
    )
    assert reached == Scene.EXPLORATION_MAP
    assert t[0] == 0.0


def test_realm_raid_in_task_unknown_recovery_resumes() -> None:
    """结界突破等待期间滞留 UNKNOWN 超过阈值时，应触发 recover_from_unknown_scene 并回到突破界面。"""
    from unittest.mock import MagicMock

    class _Clock:
        def __init__(self) -> None:
            self.t = 0.0

        def time(self) -> float:
            return self.t

        def sleep(self, s: float) -> None:
            self.t += max(0.0, s)

    clock = _Clock()
    dummy = np.zeros((900, 1600, 3), dtype=np.uint8)
    state = {"scene": Scene.UNKNOWN, "recovered": 0}

    bot = MagicMock()
    bot.detect_current_scene.side_effect = lambda: (state["scene"], dummy)

    def _recover():
        state["recovered"] += 1
        state["scene"] = Scene.REALM_RAID
        return Scene.REALM_RAID

    bot.recover_from_unknown_scene.side_effect = _recover
    cfg = RealmRaidConfig(
        unknown_recovery_delay=1.0,
        poll_interval=0.5,
        scene_wait_timeout=10.0,
        action_delay_range=(0.0, 0.0),
    )
    runner = RealmRaidRunner(bot, cfg, sleep_fn=clock.sleep, time_fn=clock.time)
    runner._dismiss_player_profile_if_present = lambda s: (False, s)
    runner._dismiss_milestone_reward_if_present = lambda s: (False, s)
    scene, _ = runner._wait_for_realm_scene()
    assert state["recovered"] == 1
    assert scene == Scene.REALM_RAID

