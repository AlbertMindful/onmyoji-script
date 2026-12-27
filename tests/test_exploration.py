from __future__ import annotations

import random
from typing import Optional

import cv2
import numpy as np
import pytest

from onmyoji.assets.path import AssetsPath
from onmyoji.bot import Bot
from onmyoji.exceptions import TemplateNotExistedError
from onmyoji.image import find_image
from onmyoji.mapping import TEMPLATES
from onmyoji.tasks.exploration import (
    AdaptiveBattleTimer,
    ExplorationConfig,
    ExplorationRunner,
    MonsterBuff,
    MonsterCandidate,
    StopReason,
    detect_monsters_with_buffs,
    detect_reward_realm_tickets,
    find_all_boss_icons,
    find_all_chest_icons,
    parse_realm_tickets,
    parse_stamina,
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


class FakeBot:
    """用于测试 ExplorationRunner 状态机、重复刷章与按 buff 筛怪的轻量替身。"""

    def __init__(self) -> None:
        self.controller = FakeController()
        self.capturer = FakeCapturer(np.zeros((900, 1600, 3), dtype=np.uint8))
        self.clicked_elements: list[tuple[SceneElement, Optional[str]]] = []
        self.scene_queue: list[Scene] = []
        self.current_scene: Scene = Scene.EXPLORATION_STAGE
        self.prepare_available: list[bool] = []
        self.auto_texts: list[Optional[str]] = []
        self.stamina_text: Optional[str] = "4.1万"
        self.chapter_stamina_text: Optional[str] = "4.1万"
        self.realm_ticket_queue: list[Optional[str]] = ["15/30"]
        self.wait_scene_ok: bool = True

    def detect_current_scene(self) -> tuple[Scene, np.ndarray]:
        if self.scene_queue:
            self.current_scene = self.scene_queue.pop(0)
        return self.current_scene, self.capturer.capture()

    def click_scene_element(
        self,
        element: SceneElement,
        text: Optional[str] = None,
        is_precise: bool = True,
    ) -> Point:
        self.clicked_elements.append((element, text))
        return Point(100, 100)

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
        if element == SceneElement.OCR_STAMINA:
            return self.stamina_text
        if element == SceneElement.OCR_EXPLORE_CHAPTER_STAMINA:
            return self.chapter_stamina_text
        if element == SceneElement.OCR_EXPLORE_REALM_TICKET:
            if len(self.realm_ticket_queue) > 1:
                return self.realm_ticket_queue.pop(0)
            return self.realm_ticket_queue[0] if self.realm_ticket_queue else None
        if element == SceneElement.OCR_BATTLE_AUTO:
            return self.auto_texts.pop(0) if self.auto_texts else None
        return None

    def wait_for_scene(
        self, target: Scene, timeout: float = 10.0, interval: float = 0.5
    ) -> None:
        if not self.wait_scene_ok:
            raise TimeoutError
        self.current_scene = target


def _fast_config(**overrides) -> ExplorationConfig:
    base = dict(
        action_delay_range=(0.0, 0.0),
        walk_delay_range=(0.0, 0.0),
        settle_delay_range=(0.0, 0.0),
        poll_interval=0.0,
        buff_observe_interval=0.0,
        retry_delay=0.0,
        scene_wait_timeout=0.0,
        enter_timeout=0.0,
        battle_enter_timeout=0.0,
        settlement_idle_ticks=1,
    )
    base.update(overrides)
    return ExplorationConfig(**base)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("4.1万", 41000),
        ("4.12 万", 41200),
        ("16521", 16521),
        ("120/100", 120),
        (" 85 / 100 ", 85),
        ("1,234/100", 1234),
        (None, None),
        ("", None),
        ("无数字", None),
    ],
)
def test_parse_stamina(raw: Optional[str], expected: Optional[int]) -> None:
    assert parse_stamina(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("30/30", (30, 30)),
        ("18/30", (18, 30)),
        (" 29 / 30 ", (29, 30)),
        (None, None),
        ("无效", None),
    ],
)
def test_parse_realm_tickets(
    raw: Optional[str], expected: Optional[tuple[int, int]]
) -> None:
    assert parse_realm_tickets(raw) == expected


def test_stops_immediately_when_realm_tickets_full() -> None:
    bot = FakeBot()
    bot.current_scene = Scene.EXPLORATION_CHAPTER
    bot.realm_ticket_queue = ["30/30"]

    runner = ExplorationRunner(
        bot,  # type: ignore[arg-type]
        _fast_config(stop_on_realm_tickets_full=True),
        sleep_fn=lambda _: None,
    )

    stats = runner.run()
    assert stats.stop_reason == StopReason.REALM_TICKETS_FULL
    assert stats.stopped_scene == Scene.EXPLORATION_CHAPTER
    assert stats.last_realm_tickets == (30, 30)
    assert stats.chapters_entered == 0


def test_repeat_chapter_stops_when_stamina_consumed_limit_reached() -> None:
    """即使顶部体力显示为粗粒度 '4.1万'，也能按累计消耗体力精准停止。"""
    bot = FakeBot()
    bot.chapter_stamina_text = "4.1万"
    bot.stamina_text = "4.1万"
    bot.realm_ticket_queue = ["10/30"]
    # 第1轮进入 -> 打1怪后回到章节页 -> 第2轮进入 -> 打1怪后累计消耗 6 体力达到上限停止
    bot.scene_queue = [
        Scene.EXPLORATION_CHAPTER,  # run() 轮1
        Scene.EXPLORATION_CHAPTER,  # enter_chapter 检查
        Scene.EXPLORATION_STAGE,    # _run_stage_loop 轮1
        Scene.UNKNOWN,              # _engage_monster 离开走廊进入战斗
        Scene.EXPLORATION_CHAPTER,  # _handle_battle 结束直接回到章节页
        Scene.EXPLORATION_CHAPTER,  # run() 轮2
        Scene.EXPLORATION_CHAPTER,  # enter_chapter 检查
        Scene.EXPLORATION_STAGE,    # _run_stage_loop 轮2
        Scene.UNKNOWN,              # _engage_monster 离开走廊进入战斗
        Scene.EXPLORATION_STAGE,    # _handle_battle 结束回到走廊
        Scene.EXPLORATION_STAGE,    # 下一轮检查体力消耗达标停止
    ]

    monster = MonsterCandidate(
        battle_icon_center=Point(1180, 360),
        buffs=frozenset({MonsterBuff.EXP}),
        buff_scores={MonsterBuff.EXP: 0.95},
    )
    runner = ExplorationRunner(
        bot,  # type: ignore[arg-type]
        _fast_config(
            repeat_chapter=True,
            max_stamina_consume=6,
            stamina_per_battle=3,
        ),
        sleep_fn=lambda _: None,
        monster_detector=lambda _: [monster],
    )

    stats = runner.run()
    assert stats.chapters_entered == 2
    assert stats.battles_completed == 2
    assert stats.stamina_consumed == 6
    assert stats.stop_reason == StopReason.STAMINA_CONSUMED_LIMIT
    assert stats.stopped_scene == Scene.EXPLORATION_STAGE


def test_filter_monsters_by_target_buff_skips_unwanted_and_attacks_matching() -> None:
    bot = FakeBot()
    bot.scene_queue = [
        Scene.EXPLORATION_STAGE,  # run()
        Scene.EXPLORATION_STAGE,  # _run_stage_loop
        Scene.UNKNOWN,            # _engage_monster 离开走廊进入战斗
        Scene.EXPLORATION_STAGE,  # _handle_battle 结束
        Scene.EXPLORATION_STAGE,  # 达到 max_battles=1 停止
    ]
    coin_only = MonsterCandidate(
        battle_icon_center=Point(600, 360),
        buffs=frozenset({MonsterBuff.COIN}),
        buff_scores={MonsterBuff.COIN: 0.92},
    )
    exp_drop = MonsterCandidate(
        battle_icon_center=Point(1180, 360),
        buffs=frozenset({MonsterBuff.EXP, MonsterBuff.DROP}),
        buff_scores={MonsterBuff.EXP: 0.91, MonsterBuff.DROP: 0.88},
    )

    runner = ExplorationRunner(
        bot,  # type: ignore[arg-type]
        _fast_config(
            target_buffs=(MonsterBuff.EXP,),
            max_battles=1,
            repeat_chapter=False,
        ),
        sleep_fn=lambda _: None,
        monster_detector=lambda _: [coin_only, exp_drop],
    )

    stats = runner.run()
    assert stats.battles_completed == 1
    assert stats.stop_reason == StopReason.MAX_BATTLES_REACHED
    # 确认只点击了带 EXP buff 的怪 (1180, 360)，跳过了仅带 COIN 的怪 (600, 360)
    assert bot.controller.clicks[0][0] == Point(1180, 360)


def test_multiframe_3d_orbit_merges_occluded_buffs() -> None:
    """模拟 3D 环绕遮挡：第1帧只看到 EXP，第2帧旋转露出 DROP，合并后命中 all=(EXP, DROP)。"""
    bot = FakeBot()
    frames = [
        [
            MonsterCandidate(
                battle_icon_center=Point(1180, 360),
                buffs=frozenset({MonsterBuff.EXP}),
                buff_scores={MonsterBuff.EXP: 0.90, MonsterBuff.DROP: 0.32},
            )
        ],
        [
            MonsterCandidate(
                battle_icon_center=Point(1184, 362),
                buffs=frozenset({MonsterBuff.DROP}),
                buff_scores={MonsterBuff.EXP: 0.35, MonsterBuff.DROP: 0.85},
            )
        ],
    ]
    call_idx = {"i": 0}

    def detector(_: np.ndarray) -> list[MonsterCandidate]:
        i = min(call_idx["i"], len(frames) - 1)
        call_idx["i"] += 1
        return frames[i]

    runner = ExplorationRunner(
        bot,  # type: ignore[arg-type]
        _fast_config(
            target_buffs=(MonsterBuff.EXP, MonsterBuff.DROP),
            buff_match_mode="all",
            buff_observe_frames=3,
        ),
        sleep_fn=lambda _: None,
        monster_detector=detector,
    )

    observed = runner.observe_monsters()
    assert len(observed) == 1
    assert observed[0].buffs == frozenset({MonsterBuff.EXP, MonsterBuff.DROP})
    assert observed[0].matches((MonsterBuff.EXP, MonsterBuff.DROP), mode="all")


def test_patrol_reverses_and_stops_when_no_matching_monsters() -> None:
    bot = FakeBot()
    bot.current_scene = Scene.EXPLORATION_STAGE
    coin_only = MonsterCandidate(
        battle_icon_center=Point(1180, 360),
        buffs=frozenset({MonsterBuff.COIN}),
        buff_scores={MonsterBuff.COIN: 0.95},
    )

    runner = ExplorationRunner(
        bot,  # type: ignore[arg-type]
        _fast_config(
            target_buffs=(MonsterBuff.DROP,),
            repeat_chapter=False,
            steps_per_sweep=2,
            max_empty_sweeps=2,
            buff_observe_frames=1,
        ),
        sleep_fn=lambda _: None,
        rng=random.Random(7),
        monster_detector=lambda _: [coin_only],
    )

    stats = runner.run()
    assert stats.stop_reason == StopReason.NO_MORE_MONSTERS
    assert stats.battles_completed == 0
    xs = [pt.x for pt, _ in bot.controller.clicks]
    assert any(x > 1000 for x in xs)
    assert any(x < 500 for x in xs)


def test_stops_gracefully_on_insufficient_stamina() -> None:
    bot = FakeBot()
    bot.current_scene = Scene.EXPLORATION_STAGE
    bot.stamina_text = "2/100"

    runner = ExplorationRunner(
        bot,  # type: ignore[arg-type]
        _fast_config(min_stamina=3, check_stamina=True),
        sleep_fn=lambda _: None,
    )

    stats = runner.run()
    assert stats.stop_reason == StopReason.INSUFFICIENT_STAMINA
    assert stats.battles_completed == 0


@pytest.mark.parametrize(
    ("asset_path", "expected_scene"),
    [
        (AssetsPath.COURTYARD_COLLAPSED, Scene.COURTYARD),
        (AssetsPath.COURTYARD_EXPANDED, Scene.COURTYARD),
        (AssetsPath.EXPLORATION_MAP, Scene.EXPLORATION_MAP),
        (AssetsPath.SOUL_ZONE, Scene.SOUL_ZONE),
        (AssetsPath.SOUL_ZONE_DETAIL, Scene.SOUL_ZONE_DETAIL),
        (AssetsPath.EXPLORATION_CHAPTER, Scene.EXPLORATION_CHAPTER),
        (AssetsPath.EXPLORATION_STAGE, Scene.EXPLORATION_STAGE),
    ],
)
def test_real_screenshots_detect_new_scenes(asset_path, expected_scene: Scene) -> None:
    img = cv2.imread(str(asset_path))
    assert img is not None, f"Missing asset screenshot: {asset_path}"

    bot = Bot(FakeCapturer(img), FakeController())  # type: ignore[arg-type]
    detected, _ = bot.detect_current_scene()
    assert detected == expected_scene


def test_real_exploration_stage_classifies_all_three_buffs() -> None:
    """用真实探索截图验证 3 只怪及其 3D 环绕奖励（经验/金币/掉落）的精准分类。"""
    img = cv2.imread(str(AssetsPath.EXPLORATION_STAGE))
    assert img is not None

    monsters = detect_monsters_with_buffs(img)
    assert len(monsters) == 3

    by_buff = {
        buff: [m for m in monsters if buff in m.buffs] for buff in MonsterBuff
    }
    assert len(by_buff[MonsterBuff.EXP]) == 2
    assert len(by_buff[MonsterBuff.COIN]) == 1
    assert len(by_buff[MonsterBuff.DROP]) == 1

    # 右上角的怪同时带有 EXP + COIN，验证“全匹配”过滤精准命中唯一目标
    both = [
        m
        for m in monsters
        if m.matches((MonsterBuff.EXP, MonsterBuff.COIN), mode="all")
    ]
    assert len(both) == 1
    assert both[0].battle_icon_center.x > 1400
    assert both[0].battle_icon_center.y < 450


def test_real_exploration_chapter_reads_stamina_and_realm_tickets() -> None:
    """用真实章节页截图验证顶部体力 '4.1万' 与突破券 '30/30' 的 OCR 识别与解析。"""
    img = cv2.imread(str(AssetsPath.EXPLORATION_CHAPTER))
    assert img is not None

    bot = Bot(FakeCapturer(img), FakeController())  # type: ignore[arg-type]
    stamina_text = bot.get_current_text_on_scene_element(
        SceneElement.OCR_EXPLORE_CHAPTER_STAMINA
    )
    ticket_text = bot.get_current_text_on_scene_element(
        SceneElement.OCR_EXPLORE_REALM_TICKET
    )
    assert parse_stamina(stamina_text) == 41000
    assert parse_realm_tickets(ticket_text) == (30, 30)


def test_exploration_recovers_from_slow_network_unknown_and_enter_retry() -> None:
    """验证弱网过场（连续 UNKNOWN）与首次进入章节超时后，可通过等待和重试自动恢复。"""
    bot = FakeBot()
    bot.scene_queue = [
        Scene.UNKNOWN,              # 初始加载中
        Scene.UNKNOWN,              # 仍在加载中
        Scene.EXPLORATION_CHAPTER,  # 加载完成
        Scene.EXPLORATION_CHAPTER,  # enter_chapter 第1次尝试（将触发超时）
        Scene.EXPLORATION_CHAPTER,  # enter_chapter 第2次重试成功
        Scene.EXPLORATION_STAGE,    # _run_stage_loop
    ]
    bot.stamina_text = "2/100"
    bot.chapter_stamina_text = "500/100"
    bot.realm_ticket_queue = ["10/30"]

    wait_calls = {"n": 0}

    def flaky_wait(target: Scene, timeout: float = 10.0, interval: float = 0.5) -> None:
        wait_calls["n"] += 1
        if wait_calls["n"] == 1:
            raise TimeoutError
        bot.current_scene = target

    bot.wait_for_scene = flaky_wait  # type: ignore[method-assign]
    clock = {"t": 0.0}

    def fake_time() -> float:
        clock["t"] += 0.1
        return clock["t"]

    runner = ExplorationRunner(
        bot,  # type: ignore[arg-type]
        _fast_config(
            action_retries=3,
            scene_wait_timeout=5.0,
            enter_timeout=5.0,
            min_stamina=3,
        ),
        sleep_fn=lambda _: None,
        time_fn=fake_time,
    )
    stats = runner.run()
    assert wait_calls["n"] == 2
    assert stats.chapters_entered == 1
    assert stats.stop_reason == StopReason.INSUFFICIENT_STAMINA


def test_detect_reward_realm_tickets_on_real_screenshot() -> None:
    """验证战斗胜利奖励截图中突破券图标与右下角数量角标识别（无数字=1，有数字按数字计）。"""
    reward_img = cv2.imread("captures/snap_20261221_134141_853.png")
    if reward_img is None:
        pytest.skip("缺少 captures/snap_20261221_134141_853.png 临时截图")

    assert detect_reward_realm_tickets(reward_img) == 1
    assert detect_reward_realm_tickets(reward_img, ocr_fn=lambda _: "3") == 3

    stage_img = cv2.imread(str(AssetsPath.EXPLORATION_STAGE))
    assert stage_img is not None
    assert detect_reward_realm_tickets(stage_img) == 0


def test_battle_reward_tickets_update_realtime_and_stop_when_full() -> None:
    """验证战斗胜利掉落突破券实时累加且单场不重复计数，满 30/30 后立刻触发停机。"""
    bot = FakeBot()
    bot.realm_ticket_queue = ["29/30"]
    bot.scene_queue = [
        Scene.EXPLORATION_CHAPTER,  # run() 初始读取 29/30
        Scene.EXPLORATION_CHAPTER,  # enter_chapter 检查
        Scene.EXPLORATION_STAGE,    # _run_stage_loop
        Scene.UNKNOWN,              # _engage_monster 进入战斗
        Scene.UNKNOWN,              # _handle_battle 结算帧 1（掉落 +1 -> 30/30）
        Scene.UNKNOWN,              # _handle_battle 结算帧 2（同场不得重复累加）
        Scene.EXPLORATION_STAGE,    # _handle_battle 结束回到走廊
        Scene.EXPLORATION_STAGE,    # 下一轮立刻检查到 30/30 停止
    ]
    monster = MonsterCandidate(
        battle_icon_center=Point(1180, 360),
        buffs=frozenset({MonsterBuff.EXP}),
        buff_scores={MonsterBuff.EXP: 0.95},
    )
    runner = ExplorationRunner(
        bot,  # type: ignore[arg-type]
        _fast_config(
            stop_on_realm_tickets_full=True,
            settlement_idle_ticks=2,
        ),
        sleep_fn=lambda _: None,
        monster_detector=lambda _: [monster],
        reward_ticket_detector=lambda _: 1,
    )

    stats = runner.run()
    assert stats.battles_completed == 1
    assert stats.realm_tickets_gained == 1
    assert stats.last_realm_tickets == (30, 30)
    assert stats.stop_reason == StopReason.REALM_TICKETS_FULL


def test_real_screenshots_detect_boss_and_chest_icons() -> None:
    """验证探索 BOSS 专属战斗图标与打完 BOSS 后的宝箱图标识别且互不误报。"""
    boss_img = cv2.imread("captures/snap_20261221_155513_376.png")
    chest_img = cv2.imread("captures/snap_20261221_155541_598.png")
    if boss_img is None or chest_img is None:
        pytest.skip("缺少 captures/ 探索 BOSS/宝箱临时截图")
    stage_img = cv2.imread(str(AssetsPath.EXPLORATION_STAGE))
    assert stage_img is not None

    bosses = find_all_boss_icons(boss_img)
    assert len(bosses) == 1
    assert abs(bosses[0].x - 516) <= 10 and abs(bosses[0].y - 340) <= 10
    assert find_all_boss_icons(chest_img) == []
    assert find_all_boss_icons(stage_img) == []

    chests = find_all_chest_icons(chest_img)
    assert len(chests) == 1
    assert abs(chests[0].x - 868) <= 10 and abs(chests[0].y - 523) <= 10
    assert find_all_chest_icons(boss_img) == []
    assert find_all_chest_icons(stage_img) == []


def test_exploration_kills_normal_monsters_first_then_boss_and_collects_chest() -> None:
    """验证先清普通目标怪，最后打 BOSS，随后点击宝箱领奖并自动退出到探索大地图。"""
    bot = FakeBot()
    bot.current_scene = Scene.EXPLORATION_STAGE
    bot.scene_queue = [
        Scene.EXPLORATION_STAGE,  # run() 起始
        Scene.EXPLORATION_STAGE,  # _run_stage_loop 第 1 轮（打普通怪）
        Scene.UNKNOWN,            # _engage_monster 进入普通怪战斗
        Scene.EXPLORATION_STAGE,  # 普通怪战斗结束回到走廊
        Scene.EXPLORATION_STAGE,  # _run_stage_loop 第 2 轮（无普通怪，开始巡逻）
        Scene.EXPLORATION_STAGE,  # 巡逻完成进入 _hunt_and_fight_boss
        Scene.UNKNOWN,            # _engage_boss 进入 BOSS 战斗
        Scene.EXPLORATION_STAGE,  # BOSS 战斗结束回到走廊（出现宝箱）
        Scene.EXPLORATION_STAGE,  # _collect_boss_chests 发现并点击宝箱
        Scene.UNKNOWN,            # 宝箱奖励弹窗，点击领取
        Scene.EXPLORATION_MAP,    # 领完宝箱自动退出到探索大地图
    ]
    normal_monster = MonsterCandidate(
        battle_icon_center=Point(1180, 360),
        buffs=frozenset({MonsterBuff.EXP}),
        buff_scores={MonsterBuff.EXP: 0.95},
    )
    normal_alive = {"flag": True}
    boss_killed = {"flag": False}
    chest_clicked = {"flag": False}

    def fake_monsters(_: np.ndarray) -> list[MonsterCandidate]:
        if normal_alive["flag"]:
            normal_alive["flag"] = False
            return [normal_monster]
        return []

    def fake_bosses(_: np.ndarray) -> list[Point]:
        return [] if boss_killed["flag"] else [Point(516, 340)]

    def fake_chests(_: np.ndarray) -> list[Point]:
        if boss_killed["flag"] and not chest_clicked["flag"]:
            return [Point(868, 523)]
        return []

    orig_click = bot.controller.click

    def tracking_click(pt: Point, area: Size) -> Point:
        if pt == Point(516, 340):
            boss_killed["flag"] = True
        if pt == Point(868, 523):
            chest_clicked["flag"] = True
        return orig_click(pt, area)

    bot.controller.click = tracking_click  # type: ignore[method-assign]

    runner = ExplorationRunner(
        bot,  # type: ignore[arg-type]
        _fast_config(
            target_buffs=(MonsterBuff.EXP,),
            repeat_chapter=False,
            steps_per_sweep=1,
            max_empty_sweeps=1,
            buff_observe_frames=1,
            attack_boss=True,
        ),
        sleep_fn=lambda _: None,
        monster_detector=fake_monsters,
        boss_detector=fake_bosses,
        chest_detector=fake_chests,
    )

    stats = runner.run()
    assert stats.battles_completed == 2
    assert stats.chapters_completed == 1
    assert stats.stopped_scene == Scene.EXPLORATION_MAP
    assert stats.stop_reason == StopReason.MAX_CHAPTERS_REACHED
    clicked_pts = [pt for pt, _ in bot.controller.clicks]
    idx_normal = clicked_pts.index(Point(1180, 360))
    idx_boss = clicked_pts.index(Point(516, 340))
    idx_chest = clicked_pts.index(Point(868, 523))
    assert idx_normal < idx_boss < idx_chest


def test_bot_navigate_out_of_exploration_stage_clicks_exit_confirm_popup() -> None:
    """验证 Bot 从探索副本导航退出时，遇到「确认退出探索吗？」弹窗能精准点击「确认」。"""
    popup_img = cv2.imread("captures/snap_20261221_161432_728.png")
    if popup_img is None:
        pytest.skip("缺少 captures/snap_20261221_161432_728.png 临时截图")
    map_img = cv2.imread(str(AssetsPath.EXPLORATION_MAP))
    assert map_img is not None

    state = {"exited": False}

    class _PopupCapturer:
        def capture(self) -> np.ndarray:
            return map_img if state["exited"] else popup_img

    class _PopupController(FakeController):
        def click(self, x: Point, clickable_area: Size) -> Point:
            super().click(x, clickable_area)
            if abs(x.x - 968) <= 30 and abs(x.y - 506) <= 25:
                state["exited"] = True
            return x

    ctrl = _PopupController()
    bot = Bot(_PopupCapturer(), ctrl)  # type: ignore[arg-type]
    bot.navigate_to(Scene.EXPLORATION_MAP)

    assert state["exited"] is True
    assert len(ctrl.clicks) == 1
    assert abs(ctrl.clicks[0][0].x - 968) <= 15
    assert abs(ctrl.clicks[0][0].y - 506) <= 15


def test_handle_battle_reuses_single_capture_per_tick() -> None:
    """验证战斗轮询每轮只截 1 张图，不再重复触发 5 次 ADB 截图。"""
    stage_img = cv2.imread(str(AssetsPath.EXPLORATION_STAGE))
    assert stage_img is not None
    blank_img = np.zeros((900, 1600, 3), dtype=np.uint8)

    frames = [blank_img, stage_img]

    class _CountingCapturer:
        def __init__(self) -> None:
            self.calls = 0

        def capture(self) -> np.ndarray:
            idx = min(self.calls, len(frames) - 1)
            self.calls += 1
            return frames[idx]

    capturer = _CountingCapturer()
    bot = Bot(capturer, FakeController())  # type: ignore[arg-type]
    runner = ExplorationRunner(
        bot,
        _fast_config(settlement_idle_ticks=2),
        sleep_fn=lambda _: None,
    )

    end_scene = runner._handle_battle()
    assert end_scene == Scene.EXPLORATION_STAGE
    # 仅 2 轮轮询（1 帧 UNKNOWN + 1 帧 EXPLORATION_STAGE），每轮严格只截 1 次图
    assert capturer.calls == 2


def test_real_exploration_screenshot_detects_unlocked_team_icon() -> None:
    """用原生探索副本截图验证未固定阵容锁图标能精准匹配且不会在结界界面误报。"""
    stage_img = cv2.imread(str(AssetsPath.EXPLORATION_STAGE))
    realm_img = cv2.imread(str(AssetsPath.REALM))
    assert stage_img is not None and realm_img is not None

    bot_stage = Bot(FakeCapturer(stage_img), FakeController())  # type: ignore[arg-type]
    assert bot_stage.exists_scene_element(
        SceneElement.ICON_EXPLORE_TEAM_UNLOCKED, screen=stage_img
    ) is True

    bot_realm = Bot(FakeCapturer(realm_img), FakeController())  # type: ignore[arg-type]
    assert bot_realm.exists_scene_element(
        SceneElement.ICON_EXPLORE_TEAM_UNLOCKED, screen=realm_img
    ) is False


def test_exploration_locks_team_before_engaging_monsters() -> None:
    """进入探索副本检测到未固定阵容时，先点击锁图标开启固定阵容，再点怪进入战斗。"""
    bot = FakeBot()
    bot.scene_queue = [
        Scene.EXPLORATION_STAGE,  # run() 初始场景
        Scene.EXPLORATION_STAGE,  # _run_stage_loop 进入走廊
        Scene.EXPLORATION_STAGE,  # 点击锁图标后复检画面（已锁定）
        Scene.UNKNOWN,            # _engage_monster 离开走廊进入战斗
        Scene.EXPLORATION_STAGE,  # _handle_battle 返回走廊
        Scene.EXPLORATION_STAGE,  # 达到 max_battles=1 停止
    ]
    team_locked = {"locked": False}
    events: list[str] = []

    orig_exists = bot.exists_scene_element
    orig_click_elem = bot.click_scene_element
    orig_ctrl_click = bot.controller.click

    def custom_exists(element: SceneElement, text=None, is_precise: bool = True) -> bool:
        if element == SceneElement.ICON_EXPLORE_TEAM_UNLOCKED:
            return not team_locked["locked"]
        return orig_exists(element, text=text, is_precise=is_precise)

    def custom_click_elem(element: SceneElement, text=None, is_precise: bool = True) -> Point:
        if element == SceneElement.ICON_EXPLORE_TEAM_UNLOCKED:
            team_locked["locked"] = True
            events.append("lock_team")
        return orig_click_elem(element, text=text, is_precise=is_precise)

    def custom_ctrl_click(x: Point, area: Size) -> Point:
        if x == Point(1180, 360):
            events.append("click_monster")
        return orig_ctrl_click(x, area)

    bot.exists_scene_element = custom_exists  # type: ignore[method-assign]
    bot.click_scene_element = custom_click_elem  # type: ignore[method-assign]
    bot.controller.click = custom_ctrl_click  # type: ignore[method-assign]

    monster = MonsterCandidate(
        battle_icon_center=Point(1180, 360),
        buffs=frozenset({MonsterBuff.EXP}),
        buff_scores={MonsterBuff.EXP: 0.95},
    )
    runner = ExplorationRunner(
        bot,  # type: ignore[arg-type]
        _fast_config(max_battles=1, repeat_chapter=False, ensure_team_locked=True),
        sleep_fn=lambda _: None,
        monster_detector=lambda _: [monster],
    )

    stats = runner.run()
    assert stats.battles_completed == 1
    assert team_locked["locked"] is True
    assert events == ["lock_team", "click_monster"]


def test_exploration_skips_team_lock_when_disabled() -> None:
    """配置 ensure_team_locked=False 时不点击固定阵容锁图标。"""
    bot = FakeBot()
    bot.scene_queue = [
        Scene.EXPLORATION_STAGE,
        Scene.EXPLORATION_STAGE,
        Scene.UNKNOWN,
        Scene.EXPLORATION_STAGE,
        Scene.EXPLORATION_STAGE,
    ]
    bot.exists_scene_element = (  # type: ignore[method-assign]
        lambda elem, text=None, is_precise=True: elem
        == SceneElement.ICON_EXPLORE_TEAM_UNLOCKED
    )
    monster = MonsterCandidate(
        battle_icon_center=Point(1180, 360),
        buffs=frozenset({MonsterBuff.EXP}),
        buff_scores={MonsterBuff.EXP: 0.95},
    )
    runner = ExplorationRunner(
        bot,  # type: ignore[arg-type]
        _fast_config(max_battles=1, repeat_chapter=False, ensure_team_locked=False),
        sleep_fn=lambda _: None,
        monster_detector=lambda _: [monster],
    )

    stats = runner.run()
    assert stats.battles_completed == 1
    assert all(
        elem != SceneElement.ICON_EXPLORE_TEAM_UNLOCKED
        for elem, _ in bot.clicked_elements
    )


def test_handle_battle_caches_auto_roi_and_skips_redundant_ocr() -> None:
    """验证战斗中确认「自动」后，只要左下角自动按钮像素未变就跳过重复 OCR，减少卡顿。"""
    stage_img = cv2.imread(str(AssetsPath.EXPLORATION_STAGE))
    assert stage_img is not None

    # 构造带纹理的战斗帧（确保自动按钮 ROI 标准差 >= 1.0）
    rng = np.random.default_rng(42)
    battle_frame = rng.integers(30, 220, size=(900, 1600, 3), dtype=np.uint8)
    frames = [battle_frame, battle_frame, battle_frame, stage_img]

    class _SeqCapturer:
        def __init__(self) -> None:
            self.idx = 0

        def capture(self) -> np.ndarray:
            img = frames[min(self.idx, len(frames) - 1)]
            self.idx += 1
            return img

    bot = Bot(_SeqCapturer(), FakeController())  # type: ignore[arg-type]
    ocr_calls = {"n": 0}

    def counting_ocr(element: SceneElement, *, screen=None):
        if element == SceneElement.OCR_BATTLE_AUTO:
            ocr_calls["n"] += 1
            return "自动"
        return None

    bot.get_current_text_on_scene_element = counting_ocr  # type: ignore[method-assign]
    runner = ExplorationRunner(
        bot,
        _fast_config(settlement_idle_ticks=2),
        sleep_fn=lambda _: None,
    )

    end_scene = runner._handle_battle()
    assert end_scene == Scene.EXPLORATION_STAGE
    # 3 帧相同战斗画面只触发 1 次 OCR，后 2 帧由 ROI 像素缓存直接放行
    assert ocr_calls["n"] == 1


def test_exploration_stage_still_detected_when_team_lock_icon_changes() -> None:
    """回归测试：探索副本开启固定阵容后锁图标像素变化，仍应稳定识别为 EXPLORATION_STAGE。"""
    stage_img = cv2.imread(str(AssetsPath.EXPLORATION_STAGE))
    assert stage_img is not None

    # 模拟点击“固定阵容”锁图标后，左侧锁区域 (1105..1162, 804..860) 变为锁定状态
    locked_img = stage_img.copy()
    locked_img[804:860, 1105:1162] = (30, 180, 240)

    bot = Bot(FakeCapturer(locked_img), FakeController())  # type: ignore[arg-type]
    detected, _ = bot.detect_current_scene()
    assert detected == Scene.EXPLORATION_STAGE
    assert (
        bot.exists_scene_element(
            SceneElement.ICON_EXPLORE_TEAM_UNLOCKED, screen=locked_img
        )
        is False
    )


def test_adaptive_battle_timer_shortens_lengthens_and_clamps() -> None:
    """验证自适应战斗计时器能根据实际耗时缩短、加长预期，并限制在上下限内。"""
    timer = AdaptiveBattleTimer(
        initial_duration=8.0,
        alpha=0.35,
        first_alpha=0.55,
        min_duration=2.0,
        max_duration=20.0,
        lock_after_samples=0,
    )

    # 1) 实际战斗比预期快（4s 结束），预期应明显缩短
    d1 = timer.record(total_duration=5.2, combat_end_elapsed=4.0, settlement_taps=2)
    assert d1 < 8.0
    assert d1 == pytest.approx(5.8, rel=1e-3)

    # 2) 未检测到「自动」但到点后 2~4 下就结算完，仍应继续缩短逼近真实战斗结束瞬间
    d2 = timer.record(total_duration=d1 + 2.5, combat_end_elapsed=None, settlement_taps=2)
    assert d2 < d1
    d2b = timer.record(total_duration=d2 + 2.5, combat_end_elapsed=None, settlement_taps=4)
    assert d2b < d2

    # 2c) 5 次点击处于最快无空等平衡点，不向上漂移
    d2c = timer.record(total_duration=d2b + 2.8, combat_end_elapsed=None, settlement_taps=5)
    assert d2c == pytest.approx(d2b, rel=1e-6)

    # 3) 实际战斗变慢（需要很多次结算点击且总耗时拉长），预期应动态加长
    d3 = timer.record(total_duration=16.2, combat_end_elapsed=None, settlement_taps=8)
    assert d3 > d2c

    # 4) 极端值应被安全截断到 [min_duration, max_duration]
    for _ in range(15):
        timer.record(total_duration=99.0, combat_end_elapsed=80.0, settlement_taps=1)
    assert timer.expected_duration <= 20.0

    for _ in range(15):
        timer.record(total_duration=0.5, combat_end_elapsed=0.2, settlement_taps=0)
    assert timer.expected_duration >= 2.0


def test_handle_battle_uses_expected_duration_and_adapts_without_20s_stall() -> None:
    """验证未识别到「自动」时按预期战斗时长直接切入快速结算、跳过冗余 OCR，并跨场动态修正预期。"""
    stage_img = cv2.imread(str(AssetsPath.EXPLORATION_STAGE))
    assert stage_img is not None

    rng = np.random.default_rng(7)
    battle_frame = rng.integers(20, 200, size=(900, 1600, 3), dtype=np.uint8)

    class _Clock:
        def __init__(self) -> None:
            self.now = 0.0

        def time(self) -> float:
            return self.now

        def sleep(self, dt: float) -> None:
            self.now += dt

    class _ScriptedCapturer:
        def __init__(self, clock: _Clock, exit_after: float) -> None:
            self.clock = clock
            self.exit_after = exit_after

        def capture(self) -> np.ndarray:
            if self.clock.now >= self.exit_after:
                return stage_img
            return battle_frame

    clock = _Clock()
    capturer = _ScriptedCapturer(clock, exit_after=6.15)
    controller = FakeController()
    bot = Bot(capturer, controller)  # type: ignore[arg-type]

    ocr_calls = {"n": 0}

    def no_auto_ocr(element: SceneElement, *, screen=None):
        if element == SceneElement.OCR_BATTLE_AUTO:
            ocr_calls["n"] += 1
        return None

    bot.get_current_text_on_scene_element = no_auto_ocr  # type: ignore[method-assign]

    cfg = _fast_config(
        battle_enter_timeout=20.0,
        expected_battle_duration=6.0,
        poll_interval=0.5,
        settle_delay_range=(0.1, 0.1),
        settlement_idle_ticks=2,
    )
    runner = ExplorationRunner(
        bot,
        cfg,
        sleep_fn=clock.sleep,
        time_fn=clock.time,
    )

    # 第一场：6.15s 结束（未触发 20s battle_enter_timeout 卡死），到 6.0s 立即切入快速结算并点 2 下退出
    end_scene = runner._handle_battle()
    assert end_scene == Scene.EXPLORATION_STAGE
    assert clock.now < 8.0
    assert len(controller.clicks) == 2
    # 预期时长应比初始 6.0s 缩短
    shortened = runner.expected_battle_duration
    assert shortened < 6.0

    # 第二场：进入结算后应跳过后续帧的 OCR_BATTLE_AUTO，且耗时拉长后预期时长随之加长
    clock.now = 0.0
    capturer.exit_after = 11.5
    ocr_calls["n"] = 0
    controller.clicks.clear()

    end_scene_2 = runner._handle_battle()
    assert end_scene_2 == Scene.EXPLORATION_STAGE
    # 进入结算后多次点击不再重复调用 OCR_BATTLE_AUTO
    assert len(controller.clicks) >= 10
    assert ocr_calls["n"] < len(controller.clicks)
    assert runner.expected_battle_duration > shortened


def test_stamina_single_frame_ocr_glitch_does_not_trigger_insufficient_stamina() -> None:
    """高体力下（如 4.0万）单帧误读为个位数（如 '9'）时，应忽略该误读而不误报体力不足。"""
    from onmyoji.tasks.exploration import ExplorationStats

    bot = FakeBot()
    bot.current_scene = Scene.EXPLORATION_CHAPTER
    bot.chapter_stamina_text = "4.0万"
    bot.stamina_text = "9"

    runner = ExplorationRunner(
        bot,  # type: ignore[arg-type]
        _fast_config(min_stamina=30, check_stamina=True),
        sleep_fn=lambda _: None,
    )
    stats = ExplorationStats()
    # 先在章节页读取到 4.0万
    assert runner._check_stop_conditions(Scene.EXPLORATION_CHAPTER, stats) is None
    assert stats.last_stamina == 40000

    # 切图回到大地图单帧误读成 '9'，不应覆盖 40000 也不应触发 INSUFFICIENT_STAMINA
    assert runner._check_stop_conditions(Scene.EXPLORATION_MAP, stats) is None
    assert stats.last_stamina == 40000


def test_observe_monsters_updates_latest_coords_and_exits_early_on_empty_frame() -> None:
    """多帧采样应使用最新一帧坐标防止点空，且首帧无怪时立即返回不浪费额外截屏。"""
    bot = FakeBot()
    capture_calls = {"n": 0}
    orig_capture = bot.capturer.capture

    def counting_capture():
        capture_calls["n"] += 1
        return orig_capture()

    bot.capturer.capture = counting_capture  # type: ignore[method-assign]

    # 1. 首帧空走廊 -> 直接返回 []，不触发后续 2 帧采样
    empty_runner = ExplorationRunner(
        bot,  # type: ignore[arg-type]
        _fast_config(target_buffs=(MonsterBuff.EXP,), buff_observe_frames=3),
        sleep_fn=lambda _: None,
        monster_detector=lambda _screen: [],
    )
    assert empty_runner.observe_monsters(initial_screen=orig_capture()) == []
    assert capture_calls["n"] == 0

    # 2. 怪物移动：第 0 帧无目标 buff 在 (500, 400)，第 1 帧移动到 (540, 405) 并露出 EXP buff
    frame_idx = {"i": 0}

    def moving_detector(_screen):
        i = frame_idx["i"]
        frame_idx["i"] += 1
        if i == 0:
            return [MonsterCandidate(Point(500, 400), frozenset())]
        return [
            MonsterCandidate(
                Point(540, 405),
                frozenset({MonsterBuff.EXP}),
                {MonsterBuff.EXP: 0.9},
            )
        ]

    move_runner = ExplorationRunner(
        bot,  # type: ignore[arg-type]
        _fast_config(target_buffs=(MonsterBuff.EXP,), buff_observe_frames=3),
        sleep_fn=lambda _: None,
        monster_detector=moving_detector,
    )
    res = move_runner.observe_monsters(initial_screen=orig_capture())
    assert len(res) == 1
    assert res[0].battle_icon_center == Point(540, 405)


def test_battle_timer_locks_sleeps_through_combat_and_persists_cache(tmp_path) -> None:
    """校准稳定后自动锁定、战斗中段直睡零截屏，并支持跨会话缓存与连续异常自动解锁。"""
    # 1. 校准 -> 自动锁定 -> 单次波动保持锁定 -> 连续两次大幅偏移才自动解锁
    timer = AdaptiveBattleTimer(
        initial_duration=8.0,
        lock_after_samples=3,
        drift_unlock_streak=2,
    )
    assert not timer.is_locked
    timer.record(total_duration=9.5, combat_end_elapsed=7.0, settlement_taps=4)
    timer.record(total_duration=9.4, combat_end_elapsed=7.0, settlement_taps=4)
    locked_val = timer.record(total_duration=9.4, combat_end_elapsed=7.0, settlement_taps=4)
    assert timer.is_locked is True

    # 锁定后常规战斗保持恒定，不抖动
    assert timer.record(total_duration=9.8, combat_end_elapsed=None, settlement_taps=3) == pytest.approx(locked_val)
    # 单次卡顿（10 次点击）不打破锁定
    assert timer.record(total_duration=14.0, combat_end_elapsed=None, settlement_taps=10) == pytest.approx(locked_val)
    assert timer.is_locked is True
    # 连续第 2 次大幅偏移 -> 自动解锁并开始重新校准
    updated_after_unlock = timer.record(total_duration=14.0, combat_end_elapsed=None, settlement_taps=10)
    assert timer.is_locked is False
    assert updated_after_unlock > locked_val

    # 2. 锁定态直睡零截屏 + 本地缓存跨会话复用
    cache_file = tmp_path / "battle_timings.json"

    class _Clock:
        def __init__(self) -> None:
            self.now = 0.0

        def time(self) -> float:
            return self.now

        def sleep(self, sec: float) -> None:
            self.now += max(0.0, sec)

    stage_img = cv2.imread(str(AssetsPath.EXPLORATION_STAGE))
    assert stage_img is not None
    battle_frame = np.zeros_like(stage_img)

    class _CountingCapturer:
        def __init__(self, clock: _Clock, exit_after: float) -> None:
            self.clock = clock
            self.exit_after = exit_after
            self.calls = 0

        def capture(self) -> np.ndarray:
            self.calls += 1
            if self.clock.now >= self.exit_after:
                return stage_img
            return battle_frame

    clock = _Clock()
    capturer = _CountingCapturer(clock, exit_after=7.2)
    controller = FakeController()
    bot = Bot(capturer, controller)  # type: ignore[arg-type]
    bot.get_current_text_on_scene_element = lambda *a, **kw: None  # type: ignore[method-assign]

    cfg = _fast_config(
        battle_enter_timeout=20.0,
        expected_battle_duration=7.0,
        battle_duration_locked=True,
        ensure_team_locked=True,
        poll_interval=0.1,
        settle_delay_range=(0.1, 0.1),
        timing_cache_path=cache_file,
        preset_team="默认/探索",
    )
    runner = ExplorationRunner(bot, cfg, sleep_fn=clock.sleep, time_fn=clock.time)
    assert runner._battle_timer.is_locked is True

    end_scene = runner._handle_battle()
    assert end_scene == Scene.EXPLORATION_STAGE
    # 前 6.0s 直睡未截屏，总共只需极少量截屏即可完成结算退出
    assert capturer.calls <= 18

    # 验证缓存写入与新 Runner 直接以锁定态加载
    from onmyoji.tasks.exploration import save_cached_battle_duration

    save_cached_battle_duration(cache_file, "explore:困难:默认/探索", 7.15)
    fresh_runner = ExplorationRunner(
        bot,
        _fast_config(
            timing_cache_path=cache_file,
            preset_team="默认/探索",
        ),
        sleep_fn=clock.sleep,
        time_fn=clock.time,
    )
    assert fresh_runner._battle_timer.is_locked is True
    assert fresh_runner.expected_battle_duration == pytest.approx(7.15)


def test_default_chapter_entry_point_centered_in_card() -> None:
    """默认第28章入口坐标应落在半透明卡片正中 (1450, 635)，远离底部秘闻/百战。"""
    from onmyoji.tui.runner import build_default_exploration_config

    cfg = build_default_exploration_config()
    assert cfg.chapter_entry_point == Point(1450, 635)


def test_exploration_reopen_chapter_recovers_from_misclick_unknown() -> None:
    """点击章节入口若误入 UNKNOWN 界面，应自动退出并重试而非空等 25s。"""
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
    state = {"scene": Scene.EXPLORATION_MAP, "clicks": 0, "recovered": 0}

    bot = MagicMock()

    def _click(pt, size):
        state["clicks"] += 1
        assert size == Size(40, 120)
        # 第 1 次点击模拟误点到秘闻（UNKNOWN），第 2 次正常打开章节弹窗
        state["scene"] = (
            Scene.UNKNOWN if state["clicks"] == 1 else Scene.EXPLORATION_CHAPTER
        )
        return pt

    def _recover():
        state["recovered"] += 1
        state["scene"] = Scene.EXPLORATION_MAP
        return Scene.EXPLORATION_MAP

    bot.controller.click.side_effect = _click
    bot.detect_current_scene.side_effect = lambda: (state["scene"], dummy)
    bot.recover_from_unknown_scene.side_effect = _recover

    cfg = ExplorationConfig(
        chapter_entry_point=Point(1450, 635),
        poll_interval=0.5,
        retry_delay=0.2,
        enter_timeout=25.0,
        action_delay_range=(0.0, 0.0),
    )
    runner = ExplorationRunner(bot, cfg, sleep_fn=clock.sleep, time_fn=clock.time)
    assert runner._reopen_chapter_from_map() is True
    assert state["recovered"] == 1
    assert state["clicks"] == 2
    assert clock.t < 8.0


def test_exploration_in_task_unknown_recovery_and_renavigate() -> None:
    """探索任务中意外进入 UNKNOWN 时，应先退出未知界面并自动导航回探索地图继续。"""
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
    state = {"scene": Scene.UNKNOWN, "recovered": 0, "navigated": []}

    bot = MagicMock()
    bot.detect_current_scene.side_effect = lambda: (state["scene"], dummy)

    def _recover():
        state["recovered"] += 1
        state["scene"] = Scene.COURTYARD
        return Scene.COURTYARD

    def _navigate(target: Scene):
        state["navigated"].append(target)
        state["scene"] = target

    bot.recover_from_unknown_scene.side_effect = _recover
    bot.navigate_to.side_effect = _navigate

    cfg = ExplorationConfig(
        check_stamina=False,
        stop_on_realm_tickets_full=False,
        unknown_recovery_delay=1.0,
        poll_interval=0.5,
        scene_wait_timeout=10.0,
        max_chapters=1,
        repeat_chapter=False,
        chapter_entry_point=Point(1450, 635),
        action_delay_range=(0.0, 0.0),
    )
    runner = ExplorationRunner(bot, cfg, sleep_fn=clock.sleep, time_fn=clock.time)
    scene, _ = runner._wait_for_scenes_with_frame((Scene.EXPLORATION_STAGE,))
    assert state["recovered"] == 1
    assert scene == Scene.COURTYARD


def test_exploration_handle_battle_exits_unknown_when_exit_button_present() -> None:
    """战斗等待期间若画面出现未知场景退出按钮（× / 左上角倒三角），应立即退出恢复。"""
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

    bot = MagicMock()
    bot.detect_current_scene.return_value = (Scene.UNKNOWN, dummy)
    bot.exists_scene_element.return_value = False
    bot.get_current_text_on_scene_element.return_value = ""
    bot._find_unknown_exit_button.return_value = (
        SceneElement.BTN_RETURN,
        Point(60, 70),
        Size(40, 40),
    )
    bot.recover_from_unknown_scene.return_value = Scene.EXPLORATION_MAP

    cfg = ExplorationConfig(
        ensure_team_locked=False,
        battle_enter_timeout=20.0,
        expected_battle_duration=15.0,
        poll_interval=1.0,
        action_delay_range=(0.0, 0.0),
        settle_delay_range=(0.0, 0.0),
    )
    runner = ExplorationRunner(bot, cfg, sleep_fn=clock.sleep, time_fn=clock.time)
    end_scene = runner._handle_battle()
    assert end_scene == Scene.EXPLORATION_MAP
    bot.recover_from_unknown_scene.assert_called_once()






