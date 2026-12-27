"""悬赏封印、秘闻副本、式神挑战的单元测试与 TUI/DSL 集成测试。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import cv2
import pytest

from onmyoji.bot import Bot
from onmyoji.dsl import ScriptInterpreter, config_to_dsl_call, load_builtin_script, validate_script
from onmyoji.tasks import (
    SecretZoneConfig,
    SecretZoneRunner,
    SecretZoneStats,
    SecretZoneStopReason,
    ShikigamiChallengeConfig,
    ShikigamiChallengeRunner,
    ShikigamiChallengeStats,
    ShikigamiChallengeStopReason,
    SoulDungeon,
    WantedQuestsConfig,
    WantedQuestsRunner,
    WantedQuestsStats,
    WantedQuestsStopReason,
    WantedSourceCandidate,
    WantedSourceType,
    parse_source_target,
    parse_wanted_cards,
    parse_wanted_detail,
    scan_secret_stages,
    scan_secret_zone_cards,
    select_best_source,
)
from onmyoji.tasks.secret_zone import _is_secret_stage_highlighted
from onmyoji.tui.app import OnmyojiTUI
from onmyoji.tui.queue_store import QueueStore
from onmyoji.tui.runner import QueuedTask, TaskType
from onmyoji.types.scene import Scene, SceneElement
from onmyoji.types.types import Point

CAPTURES = Path("captures")


def _require_capture(name: str):
    path = CAPTURES / name
    if not path.exists():
        pytest.skip(f"临时截图不存在，跳过: {path}")
    img = cv2.imread(str(path))
    if img is None:
        pytest.skip(f"无法读取临时截图，跳过: {path}")
    return img


def test_real_captures_scene_detection_and_parsers() -> None:
    """验证真实截图上的场景分类、悬赏卡片/出处解析与秘闻层数高亮检测。"""
    img_courtyard = _require_capture("snap_20261227_200156_880.png")
    img_wanted = _require_capture("snap_20261227_200208_368.png")
    img_det1 = _require_capture("snap_20261227_200217_697.png")
    img_det2 = _require_capture("snap_20261227_200240_393.png")
    img_sec_over = _require_capture("snap_20261227_204602_816.png")
    img_sec_det1 = _require_capture("snap_20261227_200228_481.png")
    img_sec_det2 = _require_capture("snap_20261227_204800_646.png")
    img_shiki = _require_capture("snap_20261227_200247_254.png")

    class _Cap:
        def __init__(self) -> None:
            self.img = None

        def capture(self):
            return self.img

    cap = _Cap()
    bot = Bot(cap, object())

    for img, expected in [
        (img_courtyard, Scene.COURTYARD),
        (img_wanted, Scene.WANTED_QUESTS),
        (img_det1, Scene.WANTED_QUESTS_DETAIL),
        (img_det2, Scene.WANTED_QUESTS_DETAIL),
        (img_sec_over, Scene.SECRET_ZONE),
        (img_sec_det1, Scene.SECRET_ZONE_DETAIL),
        (img_sec_det2, Scene.SECRET_ZONE_DETAIL),
        (img_shiki, Scene.SHIKIGAMI_CHALLENGE),
    ]:
        cap.img = img
        got, _ = bot.detect_current_scene()
        assert got is expected

    cards = parse_wanted_cards(img_wanted)
    assert len(cards) == 4
    assert cards[0].done == 3 and cards[0].total == 6
    assert cards[2].target_name == "帚神" and cards[2].done == 0 and cards[2].total == 10

    det1 = parse_wanted_detail(img_det1)
    assert det1.remaining == 3
    best1 = select_best_source(det1.sources, det1.remaining)
    assert best1 is not None
    assert best1.source_type is WantedSourceType.SECRET_ZONE
    assert "浪客远道" in best1.location

    det2 = parse_wanted_detail(img_det2)
    assert det2.remaining == 10
    best2 = select_best_source(det2.sources, det2.remaining)
    assert best2 is not None
    assert best2.source_type is WantedSourceType.SHIKIGAMI_CHALLENGE
    best2_no_ticket = select_best_source(
        det2.sources, det2.remaining, allow_challenge_ticket=False
    )
    assert best2_no_ticket is not None
    assert best2_no_ticket.source_type is WantedSourceType.EXPLORATION

    zone_cards = scan_secret_zone_cards(img_sec_over)
    assert any("夏之风物诗" in name for name, _ in zone_cards)

    stages1 = scan_secret_stages(img_sec_det1)
    highlighted = [cn for cn, pt, _ in stages1 if _is_secret_stage_highlighted(img_sec_det1, pt)]
    assert highlighted == ["叁"]


def test_select_best_source_skips_demon_seal_and_parses_targets() -> None:
    """验证跳过妖气封印、效率优选与各副本目标参数解析。"""
    cands = [
        WantedSourceCandidate(
            source_type=WantedSourceType.DEMON_SEAL,
            location="骨女",
            count=8,
            go_point=Point(1380, 378),
        ),
        WantedSourceCandidate(
            source_type=WantedSourceType.EXPLORATION,
            location="第六章",
            count=6,
            go_point=Point(1380, 472),
        ),
        WantedSourceCandidate(
            source_type=WantedSourceType.SECRET_ZONE,
            location="浪客远道·叁",
            count=7,
            go_point=Point(1380, 566),
        ),
    ]
    best = select_best_source(cands, remaining=6, skip_demon_seal=True)
    assert best is not None
    assert best.source_type is WantedSourceType.SECRET_ZONE

    only_demon = [cands[0]]
    assert select_best_source(only_demon, remaining=4, skip_demon_seal=True) is None

    assert parse_source_target(WantedSourceType.SECRET_ZONE, "浪客远道·叁") == {
        "zone_name": "浪客远道",
        "stage": "叁",
    }
    assert parse_source_target(WantedSourceType.SOUL_ZONE, "御魂三层") == {
        "dungeon": SoulDungeon.OROCHI,
        "stage": "三层",
    }


def test_secret_zone_and_shikigami_challenge_runners() -> None:
    """验证秘闻与式神挑战运行器的完整单轮战斗循环。"""

    class _FakeController:
        def __init__(self) -> None:
            self.clicks: list[Point] = []

        def click(self, pt: Point, size: Any = None) -> None:
            self.clicks.append(pt)

        def swipe(self, *args: Any, **kwargs: Any) -> None:
            pass

    class _FakeBot:
        def __init__(self, scenes: list[Scene]) -> None:
            self.controller = _FakeController()
            self._scenes = list(scenes)
            self.clicked_elements: list[SceneElement] = []

        def detect_current_scene(self) -> tuple[Scene, Any]:
            if len(self._scenes) > 1:
                return self._scenes.pop(0), None
            return self._scenes[0], None

        def click_scene_element(self, elem: SceneElement, screen: Any = None) -> None:
            self.clicked_elements.append(elem)

    # 1. SecretZoneRunner (from bounty jump -> SECRET_ZONE_DETAIL)
    sz_bot = _FakeBot(
        [
            Scene.SECRET_ZONE_DETAIL,
            Scene.BATTLE_PREPARE,
            Scene.UNKNOWN,
            Scene.SECRET_ZONE_DETAIL,
            Scene.SECRET_ZONE_DETAIL,
        ]
    )
    sz_runner = SecretZoneRunner(
        sz_bot,
        SecretZoneConfig(use_current_selection=True, max_battles=1),
        sleep_fn=lambda _: None,
    )
    sz_stats = sz_runner.run()
    assert sz_stats.battles_completed == 1
    assert sz_stats.stop_reason is SecretZoneStopReason.MAX_BATTLES_REACHED
    assert SceneElement.BTN_SECRET_ZONE_CHALLENGE in sz_bot.clicked_elements
    assert SceneElement.BTN_BATTLE_PREPARE in sz_bot.clicked_elements

    # 2. ShikigamiChallengeRunner (from bounty jump -> SHIKIGAMI_CHALLENGE)
    sc_bot = _FakeBot(
        [
            Scene.SHIKIGAMI_CHALLENGE,
            Scene.BATTLE_PREPARE,
            Scene.UNKNOWN,
            Scene.SHIKIGAMI_CHALLENGE,
            Scene.SHIKIGAMI_CHALLENGE,
        ]
    )
    sc_runner = ShikigamiChallengeRunner(
        sc_bot,
        ShikigamiChallengeConfig(use_current_selection=True, max_battles=1),
        sleep_fn=lambda _: None,
    )
    sc_stats = sc_runner.run()
    assert sc_stats.battles_completed == 1
    assert sc_stats.stop_reason is ShikigamiChallengeStopReason.MAX_BATTLES_REACHED
    assert SceneElement.BTN_SHIKIGAMI_CHALLENGE in sc_bot.clicked_elements


def test_wanted_quests_runner_delegates_to_builtin_runners(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证悬赏封印正确跳过妖气并委托内置秘闻运行器完成战斗。"""
    import onmyoji.tasks.wanted_quests as wq_mod

    class _FakeController:
        def __init__(self) -> None:
            self.clicks: list[Point] = []

        def click(self, pt: Point, size: Any = None) -> None:
            self.clicks.append(pt)

        def swipe(self, *args: Any, **kwargs: Any) -> None:
            pass

    class _FakeBot:
        def __init__(self) -> None:
            self.controller = _FakeController()
            self._seq = [
                Scene.WANTED_QUESTS,
                Scene.WANTED_QUESTS_DETAIL,
                Scene.SECRET_ZONE_DETAIL,
                Scene.WANTED_QUESTS,
                Scene.WANTED_QUESTS,
            ]

        def detect_current_scene(self) -> tuple[Scene, Any]:
            sc = self._seq.pop(0) if len(self._seq) > 1 else self._seq[0]
            return sc, object()

        def navigate_to(self, target: Scene) -> None:
            pass

        def click_scene_element(self, elem: SceneElement, screen: Any = None) -> None:
            pass

    card_calls = {"n": 0}

    def _fake_parse_cards(screen: Any):
        card_calls["n"] += 1
        if card_calls["n"] == 1:
            return [
                wq_mod.WantedCardSnapshot(
                    slot_index=0,
                    target_name="傀儡师",
                    done=3,
                    total=6,
                    click_point=Point(305, 450),
                )
            ]
        return []

    def _fake_parse_detail(screen: Any):
        return wq_mod.WantedDetailSnapshot(
            target_name="傀儡师",
            done=3,
            total=6,
            sources=(
                WantedSourceCandidate(
                    source_type=WantedSourceType.DEMON_SEAL,
                    location="骨女",
                    count=10,
                    go_point=Point(1380, 378),
                ),
                WantedSourceCandidate(
                    source_type=WantedSourceType.SECRET_ZONE,
                    location="浪客远道·叁",
                    count=7,
                    go_point=Point(1380, 472),
                ),
            ),
        )

    monkeypatch.setattr(wq_mod, "parse_wanted_cards", _fake_parse_cards)
    monkeypatch.setattr(wq_mod, "parse_wanted_detail", _fake_parse_detail)

    delegated_configs: list[SecretZoneConfig] = []

    class _FakeSecretRunner:
        def __init__(self, bot: Any, cfg: SecretZoneConfig, **kwargs: Any) -> None:
            delegated_configs.append(cfg)

        def run(self) -> SecretZoneStats:
            return SecretZoneStats(
                battles_completed=1,
                stamina_consumed=3,
                stop_reason=SecretZoneStopReason.MAX_BATTLES_REACHED,
                stopped_scene=Scene.SECRET_ZONE_DETAIL,
            )

    runner = WantedQuestsRunner(
        _FakeBot(),
        WantedQuestsConfig(skip_demon_seal=True),
        sleep_fn=lambda _: None,
        secret_zone_runner_factory=_FakeSecretRunner,
    )
    stats = runner.run()
    assert stats.stop_reason is WantedQuestsStopReason.ALL_COMPLETED
    assert stats.bounties_completed == 1
    assert stats.battles_completed == 1
    assert stats.stamina_consumed == 3
    assert len(delegated_configs) == 1
    assert delegated_configs[0].zone_name == "浪客远道"
    assert delegated_configs[0].stage == "叁"
    assert delegated_configs[0].use_current_selection is True
    assert delegated_configs[0].max_battles == 1


def test_dsl_and_queue_store_roundtrip_for_new_builtins(tmp_path: Path) -> None:
    """验证 3 个新内置配置的 DSL 脚本加载、静态校验、解释执行与队列持久化。"""
    configs = [
        (TaskType.WANTED_QUESTS, WantedQuestsConfig(skip_demon_seal=True, allow_challenge_ticket=False, max_bounties=3)),
        (TaskType.SECRET_ZONE, SecretZoneConfig(zone_name="夏之风物诗", stage="壹", max_battles=5)),
        (TaskType.SHIKIGAMI_CHALLENGE, ShikigamiChallengeConfig(chapter_name="第五章", shikigami_name="帚神", max_battles=2)),
    ]

    for _, cfg in configs:
        script_name, params = config_to_dsl_call(cfg)
        script = load_builtin_script(script_name)
        validate_script(script.code)
        assert isinstance(params, dict)

    called: list[str] = []
    interp = ScriptInterpreter(
        run_exploration=lambda c: None,  # type: ignore[arg-type]
        run_realm_raid=lambda c: None,  # type: ignore[arg-type]
        run_secret_zone=lambda c: (
            called.append(f"secret:{c.zone_name}:{c.stage}"),
            SecretZoneStats(battles_completed=1, stop_reason=SecretZoneStopReason.MAX_BATTLES_REACHED),
        )[1],
        run_shikigami_challenge=lambda c: (
            called.append(f"shiki:{c.chapter_name}:{c.shikigami_name}"),
            ShikigamiChallengeStats(battles_completed=1, stop_reason=ShikigamiChallengeStopReason.MAX_BATTLES_REACHED),
        )[1],
        run_wanted_quests=lambda c: (
            called.append(f"wanted:{c.skip_demon_seal}:{c.allow_challenge_ticket}"),
            WantedQuestsStats(bounties_completed=1, battles_completed=1, stop_reason=WantedQuestsStopReason.ALL_COMPLETED),
        )[1],
    )
    for _, cfg in configs:
        name, params = config_to_dsl_call(cfg)
        interp.execute(load_builtin_script(name).code, params=params)
    assert called == [
        "wanted:True:False",
        "secret:夏之风物诗:壹",
        "shiki:第五章:帚神",
    ]

    store = QueueStore(tmp_path / "queue.json")
    tasks = [QueuedTask(task_type=tt, config=cfg) for tt, cfg in configs]
    store.save(tasks, return_to_courtyard=True)
    loaded, ret = store.load()
    assert ret is True
    assert [t.task_type for t in loaded] == [tt for tt, _ in configs]
    assert loaded[0].config == configs[0][1]
    assert loaded[1].config == configs[1][1]
    assert loaded[2].config == configs[2][1]


def test_tui_can_add_wanted_secret_and_shikigami_tasks(tmp_path: Path) -> None:
    """验证 TUI 表单可正常切换并添加悬赏封印、秘闻副本、式神挑战到队列。"""

    async def _run() -> None:
        app = OnmyojiTUI(
            queue_file=tmp_path / "tui_queue.json",
            scripts_file=tmp_path / "custom_scripts.json",
        )
        async with app.run_test() as pilot:
            select = app.query_one("#select-task-type")

            for tt in (TaskType.WANTED_QUESTS, TaskType.SECRET_ZONE, TaskType.SHIKIGAMI_CHALLENGE):
                select.value = tt.value
                await pilot.pause()
                await pilot.click("#btn-add-task")
                await pilot.pause()

            assert [t.task_type for t in app._tasks] == [
                TaskType.WANTED_QUESTS,
                TaskType.SECRET_ZONE,
                TaskType.SHIKIGAMI_CHALLENGE,
            ]

    asyncio.run(_run())
