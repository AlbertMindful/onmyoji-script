"""多场景实时资源读取与智能按需跳转探测的单元测试。"""

from __future__ import annotations

from typing import Any, Optional

import numpy as np
import pytest

from onmyoji.dsl import ScriptInterpreter, ScriptRuntimeError, ScriptState, validate_script
from onmyoji.dsl_frontend import compile_high_level_dsl
from onmyoji.tasks import (
    AwakeningDungeon,
    AwakeningZoneConfig,
    AwakeningZoneStats,
    AwakeningZoneStopReason,
    ExplorationConfig,
    ExplorationStats,
    RealmRaidConfig,
    RealmRaidStats,
    SoulZoneConfig,
    SoulZoneStats,
    SoulZoneStopReason,
    StopReason,
    probe_resource_group,
    read_visible_resources,
    resolve_probe_group,
)
from onmyoji.types.scene import Scene, SceneElement


class _FakeController:
    def __init__(self) -> None:
        self.clicks: list[tuple[Any, Any]] = []

    def click(self, point: Any, size: Any = None) -> None:
        self.clicks.append((point, size))


class _FakeProbeBot:
    """模拟多场景导航、页签切换与 OCR 读取的轻量 Bot。"""

    def __init__(
        self,
        initial_scene: Scene,
        ocr_map: dict[Scene, dict[SceneElement, str]],
    ) -> None:
        self.scene = initial_scene
        self.ocr_map = ocr_map
        self.controller = _FakeController()
        self.nav_history: list[Scene] = []
        self.screen = np.zeros((900, 1600, 3), dtype=np.uint8)

    def detect_current_scene(self) -> tuple[Scene, np.ndarray]:
        return self.scene, self.screen

    def navigate_to(self, target: Scene) -> None:
        self.nav_history.append(target)
        self.scene = target

    def get_current_text_on_scene_element(
        self, element: SceneElement, screen: Optional[np.ndarray] = None
    ) -> Optional[str]:
        return self.ocr_map.get(self.scene, {}).get(element)


class TestReadVisibleResources:
    def test_exploration_map_reads_all_three_resources_in_one_frame(self) -> None:
        bot = _FakeProbeBot(
            Scene.EXPLORATION_MAP,
            {
                Scene.EXPLORATION_MAP: {
                    SceneElement.OCR_STAMINA: "48251",
                    SceneElement.OCR_EXPLORE_MAP_REALM_TICKET: "24/30",
                    SceneElement.OCR_EXPLORE_CHALLENGE_TICKET: "152",
                }
            },
        )
        state = ScriptState()
        updated = read_visible_resources(bot, Scene.EXPLORATION_MAP, bot.screen, state)

        assert updated == {"stamina", "tickets", "challenge_tickets"}
        assert state.stamina == 48251
        assert state.tickets == 24
        assert state.ticket_cap == 30
        assert state.challenge_tickets == 152
        assert bot.nav_history == []

    def test_soul_zone_detail_reads_stamina_and_both_scales(self) -> None:
        bot = _FakeProbeBot(
            Scene.SOUL_ZONE_DETAIL,
            {
                Scene.SOUL_ZONE_DETAIL: {
                    SceneElement.OCR_STAMINA: "48200",
                    SceneElement.OCR_SOUL_STORAGE: "5968/8000",
                    SceneElement.OCR_SOUL_GOLDEN_SCALES: "160",
                }
            },
        )
        state = ScriptState()
        updated = read_visible_resources(bot, Scene.SOUL_ZONE_DETAIL, None, state)

        assert "stamina" in updated
        assert "soul_orochi" in updated
        assert state.stamina == 48200
        assert state.orochi_scales == 5968
        assert state.orochi_scales_cap == 8000
        assert state.golden_scales == 160

    def test_awakening_zone_detail_reads_three_tiers(self) -> None:
        bot = _FakeProbeBot(
            Scene.AWAKENING_ZONE_DETAIL,
            {
                Scene.AWAKENING_ZONE_DETAIL: {
                    SceneElement.OCR_AWAKENING_STAMINA: "48100",
                    SceneElement.OCR_AWAKENING_MATERIAL_HIGH: "87",
                    SceneElement.OCR_AWAKENING_MATERIAL_MID: "1052",
                    SceneElement.OCR_AWAKENING_MATERIAL_LOW: "123",
                }
            },
        )
        state = ScriptState(last_awakening_element="wind")
        updated = read_visible_resources(bot, Scene.AWAKENING_ZONE_DETAIL, None, state)

        assert "stamina" in updated
        assert "awakening:wind" in updated
        assert state.wind_high == 87
        assert state.wind_mid == 1052
        assert state.wind_low == 123
        assert state.awakening_high == 87
        assert state.awakening_mid == 1052
        assert state.awakening_low == 123


class TestProbeResourceGroup:
    def test_auto_navigates_from_courtyard_to_exploration_map(self) -> None:
        bot = _FakeProbeBot(
            Scene.COURTYARD,
            {
                Scene.COURTYARD: {SceneElement.OCR_STAMINA: "48251"},
                Scene.EXPLORATION_MAP: {
                    SceneElement.OCR_STAMINA: "48251",
                    SceneElement.OCR_EXPLORE_MAP_REALM_TICKET: "28/30",
                    SceneElement.OCR_EXPLORE_CHALLENGE_TICKET: "152",
                },
            },
        )
        state = ScriptState()
        updated = probe_resource_group(
            bot, state, "challenge_tickets", sleep_fn=lambda _: None
        )

        assert bot.nav_history == [Scene.EXPLORATION_MAP]
        assert "challenge_tickets" in updated
        assert state.challenge_tickets == 152
        assert state.tickets == 28

    def test_auto_navigates_to_soul_zone_and_enters_orochi_detail(self) -> None:
        bot = _FakeProbeBot(
            Scene.COURTYARD,
            {
                Scene.SOUL_ZONE_DETAIL: {
                    SceneElement.OCR_STAMINA: "48000",
                    SceneElement.OCR_SOUL_STORAGE: "5968/8000",
                    SceneElement.OCR_SOUL_GOLDEN_SCALES: "160",
                }
            },
        )

        def _click_enters_detail(point: Any, size: Any = None) -> None:
            bot.controller.clicks.append((point, size))
            if bot.scene == Scene.SOUL_ZONE:
                bot.scene = Scene.SOUL_ZONE_DETAIL

        bot.controller.click = _click_enters_detail  # type: ignore[method-assign]
        state = ScriptState()
        updated = probe_resource_group(
            bot, state, "soul_orochi", sleep_fn=lambda _: None
        )

        assert bot.nav_history == [Scene.SOUL_ZONE]
        assert len(bot.controller.clicks) == 1
        assert "soul_orochi" in updated
        assert state.orochi_scales == 5968
        assert state.golden_scales == 160

    def test_auto_navigates_to_awakening_zone_and_reads_specific_kirin(self) -> None:
        bot = _FakeProbeBot(
            Scene.COURTYARD,
            {
                Scene.AWAKENING_ZONE_DETAIL: {
                    SceneElement.OCR_AWAKENING_STAMINA: "47900",
                    SceneElement.OCR_AWAKENING_MATERIAL_HIGH: "64",
                    SceneElement.OCR_AWAKENING_MATERIAL_MID: "320",
                    SceneElement.OCR_AWAKENING_MATERIAL_LOW: "510",
                }
            },
        )

        def _click_enters_detail(point: Any, size: Any = None) -> None:
            bot.controller.clicks.append((point, size))
            if bot.scene == Scene.AWAKENING_ZONE:
                bot.scene = Scene.AWAKENING_ZONE_DETAIL

        bot.controller.click = _click_enters_detail  # type: ignore[method-assign]
        state = ScriptState()
        updated = probe_resource_group(
            bot, state, "awakening:thunder", sleep_fn=lambda _: None
        )

        assert bot.nav_history == [Scene.AWAKENING_ZONE]
        assert "awakening:thunder" in updated
        assert state.thunder_high == 64
        assert state.thunder_mid == 320
        assert state.thunder_low == 510
        assert state.fire_high is None


class TestInterpreterLazyProbing:
    @staticmethod
    def _make_interp(
        prober: Optional[Any] = None,
        *,
        explore_stats: Optional[ExplorationStats] = None,
        soul_stats: Optional[SoulZoneStats] = None,
        awk_stats: Optional[AwakeningZoneStats] = None,
    ) -> ScriptInterpreter:
        def _run_exp(cfg: ExplorationConfig) -> ExplorationStats:
            return explore_stats or ExplorationStats(
                battles_completed=1,
                stamina_consumed=3,
                last_stamina=1000,
                last_realm_tickets=(10, 30),
                last_challenge_tickets=88,
                stop_reason=StopReason.MAX_CHAPTERS_REACHED,
            )

        def _run_realm(cfg: RealmRaidConfig) -> RealmRaidStats:
            return RealmRaidStats(battles_attempted=1, battles_won=1, last_tickets=(9, 30))

        def _run_soul(cfg: SoulZoneConfig) -> SoulZoneStats:
            return soul_stats or SoulZoneStats(
                battles_completed=1,
                stamina_consumed=12,
                last_stamina=988,
                last_storage=(6000, 8000),
                last_golden_scales=180,
                stop_reason=SoulZoneStopReason.MAX_BATTLES_REACHED,
            )

        def _run_awk(cfg: AwakeningZoneConfig) -> AwakeningZoneStats:
            return awk_stats or AwakeningZoneStats(
                battles_completed=1,
                stamina_consumed=6,
                last_stamina=982,
                last_materials=(90, 500, 120),
                stop_reason=AwakeningZoneStopReason.MAX_BATTLES_REACHED,
            )

        return ScriptInterpreter(
            run_exploration=_run_exp,
            run_realm_raid=_run_realm,
            run_soul_zone=_run_soul,
            run_awakening_zone=_run_awk,
            resource_prober=prober,
        )

    def test_unused_resources_never_trigger_probe(self) -> None:
        calls: list[tuple[str, bool]] = []

        def _prober(st: ScriptState, group: str, force: bool) -> set[str]:
            calls.append((group, force))
            return set()

        interp = self._make_interp(_prober)
        interp.execute("explore.run(chapters=1)")
        assert calls == []
        # 被动同步已直接写入缓存
        assert interp.state.challenge_tickets == 88

    def test_lazy_probe_triggers_once_and_caches_same_scene_siblings(self) -> None:
        calls: list[tuple[str, bool]] = []

        def _prober(st: ScriptState, group: str, force: bool) -> set[str]:
            calls.append((group, force))
            if group == "soul_orochi":
                st.orochi_scales = 5968
                st.orochi_scales_cap = 8000
                st.golden_scales = 160
                return {"soul_orochi"}
            return set()

        interp = self._make_interp(_prober)
        logs: list[str] = []
        interp.env["log"] = lambda *args: logs.append(" ".join(str(a) for a in args))
        interp.execute(
            """
if golden_scales < 200 and orochi_scales < 7500:
    log(f"{golden_scales}/{orochi_scales}/{state.orochi_scales_cap}")
"""
        )
        assert calls == [("soul_orochi", False)]
        assert logs == ["160/5968/8000"]

    def test_failed_probe_does_not_infinite_retry(self) -> None:
        calls: list[str] = []

        def _failing_prober(st: ScriptState, group: str, force: bool) -> set[str]:
            calls.append(group)
            return set()

        interp = self._make_interp(_failing_prober)
        interp.execute(
            """
x = golden_scales
y = golden_scales
z = orochi_scales
"""
        )
        assert calls == ["soul_orochi"]
        assert interp.state.golden_scales is None

    def test_refresh_forces_reprobe_and_supports_aliases(self) -> None:
        calls: list[tuple[str, bool]] = []

        def _prober(st: ScriptState, group: str, force: bool) -> set[str]:
            calls.append((group, force))
            if group == "awakening:fire":
                cur = (st.fire_high or 40) + 10
                st.awakening_materials["fire"] = (cur, 100, 200)
                st.last_awakening_element = "fire"
                return {"awakening:fire", "awakening:current"}
            return set()

        interp = self._make_interp(_prober)
        interp.execute(
            """
a = fire_high
refresh("fire")
b = fire_high
"""
        )
        assert calls == [("awakening:fire", False), ("awakening:fire", True)]
        assert interp.env["a"] == 50
        assert interp.env["b"] == 60

        with pytest.raises(ScriptRuntimeError):
            interp.execute('refresh("invalid_target")')

    def test_high_level_oas_uses_new_states_and_refresh(self) -> None:
        calls: list[tuple[str, bool]] = []

        def _prober(st: ScriptState, group: str, force: bool) -> set[str]:
            calls.append((group, force))
            if group == "awakening:fire":
                st.awakening_materials["fire"] = (30, 80, 120)
                st.last_awakening_element = "fire"
                return {"awakening:fire", "awakening:current"}
            if group == "soul_orochi":
                st.orochi_scales = 5000
                st.golden_scales = 220
                return {"soul_orochi"}
            if group == "challenge_tickets":
                st.challenge_tickets = 12
                return {"challenge_tickets"}
            return set()

        src = """
if fire_high < 50:
    awaken fire "拾层" for 1 battles

refresh soul
if golden_scales is not empty and challenge_tickets is not empty:
    log f"{fire_high}/{golden_scales}/{challenge_tickets}"
"""
        compiled = compile_high_level_dsl(src)
        assert 'refresh("soul")' in compiled
        validate_script(src)

        interp = self._make_interp(_prober)
        logs: list[str] = []
        interp.env["log"] = lambda *args: logs.append(" ".join(str(a) for a in args))
        interp.execute(src)

        # fire_high 先按需探测到 30 -> 触发 1 场火麒麟觉醒（被动更新为 90）-> refresh soul -> challenge_tickets 按需探测
        assert ("awakening:fire", False) in calls
        assert ("soul_orochi", True) in calls
        assert ("challenge_tickets", False) in calls
        assert logs == ["90/220/12"]

    def test_resolve_probe_group_aliases(self) -> None:
        assert resolve_probe_group("golden_scales") == "soul_orochi"
        assert resolve_probe_group("orochi_scales") == "soul_orochi"
        assert resolve_probe_group("challenge_tickets") == "challenge_tickets"
        assert resolve_probe_group("fire_high") == "awakening:fire"
        assert resolve_probe_group("火") == "awakening:fire"
        assert resolve_probe_group("雷") == "awakening:thunder"
        assert resolve_probe_group("unknown_xyz") is None
