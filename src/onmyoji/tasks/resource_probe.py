"""多场景实时资源读取与智能按需跳转探测模块。

当自定义脚本（DSL）引用某个尚未缓存的实时资源状态（例如 `golden_scales`、`orochi_scales`、
`challenge_tickets`、`fire_high`、`wind_mid` 等）时：
1. 先在当前画面零开销读取所有可见资源（同屏顺带缓存多个状态）；
2. 若目标资源不在当前场景可见，则自动导航至展示该资源的最小目标场景（必要时切换页签），
   单帧一次性读取该场景可见的全部资源并写回 `ScriptState` 缓存；
3. 未被脚本引用的资源永远不会触发跳转。
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable, Optional

import numpy as np

from onmyoji.bot import Bot
from onmyoji.logger import get_logger
from onmyoji.tasks.awakening_zone import (
    AwakeningDungeon,
    _DETAIL_TAB_ROIS as _AWK_TAB_ROIS,
    _OVERVIEW_CARD_ZONES as _AWK_CARD_ZONES,
    detect_active_awakening_dungeon,
    normalize_awakening_dungeon,
)
from onmyoji.tasks.exploration import parse_realm_tickets, parse_stamina
from onmyoji.tasks.soul_zone import (
    SoulDungeon,
    _DETAIL_TAB_ROIS as _SOUL_TAB_ROIS,
    _OVERVIEW_CARD_ZONES as _SOUL_CARD_ZONES,
    detect_active_soul_dungeon,
    parse_soul_storage,
)
from onmyoji.types.scene import Scene, SceneElement
from onmyoji.types.types import Point, Size

logger = get_logger(__name__)

_INT_RE = re.compile(r"(\d+)")

# 实时资源状态名 -> 探测分组标识
RESOURCE_PROBE_GROUPS: dict[str, str] = {
    # 体力
    "stamina": "stamina",
    "has_stamina": "stamina",
    # 探索地图 / 突破券 / 式神挑战券
    "tickets": "tickets",
    "ticket_cap": "tickets",
    "tickets_full": "tickets",
    "tickets_empty": "tickets",
    "has_tickets": "tickets",
    "challenge_tickets": "challenge_tickets",
    # 御魂（八岐大蛇详情页：紫蛇皮/御魂上限 + 金蛇皮/大蛇的逆鳞）
    "orochi_scales": "soul_orochi",
    "orochi_scales_cap": "soul_orochi",
    "golden_scales": "soul_orochi",
    # 觉醒材料（按四麒麟分别缓存，外加当前/最近一次觉醒材料快捷属性）
    "awakening_high": "awakening:current",
    "awakening_mid": "awakening:current",
    "awakening_low": "awakening:current",
    "fire_high": "awakening:fire",
    "fire_mid": "awakening:fire",
    "fire_low": "awakening:fire",
    "wind_high": "awakening:wind",
    "wind_mid": "awakening:wind",
    "wind_low": "awakening:wind",
    "water_high": "awakening:water",
    "water_mid": "awakening:water",
    "water_low": "awakening:water",
    "thunder_high": "awakening:thunder",
    "thunder_mid": "awakening:thunder",
    "thunder_low": "awakening:thunder",
}

# refresh() 别名映射
_REFRESH_ALIASES: dict[str, str] = {
    "explore": "challenge_tickets",
    "explore_map": "challenge_tickets",
    "soul": "soul_orochi",
    "orochi": "soul_orochi",
    "scales": "soul_orochi",
    "awakening": "awakening:current",
    "fire": "awakening:fire",
    "wind": "awakening:wind",
    "water": "awakening:water",
    "thunder": "awakening:thunder",
    "火": "awakening:fire",
    "风": "awakening:wind",
    "水": "awakening:water",
    "雷": "awakening:thunder",
}


def resolve_probe_group(target: str) -> Optional[str]:
    """将状态名或刷新别名归一化为探测分组标识。"""
    key = str(target or "").strip().lower()
    if key in RESOURCE_PROBE_GROUPS:
        return RESOURCE_PROBE_GROUPS[key]
    if key in _REFRESH_ALIASES:
        return _REFRESH_ALIASES[key]
    return None


def _parse_int(text: Optional[str]) -> Optional[int]:
    if not text:
        return None
    cleaned = text.replace(",", "").replace(" ", "")
    m = _INT_RE.search(cleaned)
    return int(m.group(1)) if m else None


def _get_text(bot: Any, element: SceneElement, screen: Optional[np.ndarray]) -> Optional[str]:
    try:
        if screen is not None and isinstance(getattr(bot, "_bot", bot), Bot):
            return bot.get_current_text_on_scene_element(element, screen=screen)
        return bot.get_current_text_on_scene_element(element)
    except Exception:
        return None


def _update_awakening_state(
    state: Any,
    element_key: str,
    high: Optional[int],
    mid: Optional[int],
    low: Optional[int],
) -> bool:
    if high is None and mid is None and low is None:
        return False
    prev = state.awakening_materials.get(element_key, (None, None, None))
    merged = (
        high if high is not None else prev[0],
        mid if mid is not None else prev[1],
        low if low is not None else prev[2],
    )
    state.awakening_materials[element_key] = merged
    state.last_awakening_element = element_key
    return True


def read_visible_resources(
    bot: Any,
    scene: Scene,
    screen: Optional[np.ndarray],
    state: Any,
) -> set[str]:
    """零跳转读取当前画面上所有可见的资源状态并写入 `state`，返回成功刷新的分组集合。"""
    updated: set[str] = set()

    if scene == Scene.EXPLORATION_MAP:
        stamina = parse_stamina(_get_text(bot, SceneElement.OCR_STAMINA, screen))
        if stamina is not None:
            state.stamina = stamina
            updated.add("stamina")
        tickets = parse_realm_tickets(
            _get_text(bot, SceneElement.OCR_EXPLORE_MAP_REALM_TICKET, screen)
        )
        if tickets is not None:
            state.tickets, state.ticket_cap = tickets
            updated.add("tickets")
        ct = _parse_int(_get_text(bot, SceneElement.OCR_EXPLORE_CHALLENGE_TICKET, screen))
        if ct is not None:
            state.challenge_tickets = ct
            updated.add("challenge_tickets")
        return updated

    if scene == Scene.EXPLORATION_CHAPTER:
        stamina = parse_stamina(
            _get_text(bot, SceneElement.OCR_EXPLORE_CHAPTER_STAMINA, screen)
        )
        if stamina is not None:
            state.stamina = stamina
            updated.add("stamina")
        tickets = parse_realm_tickets(
            _get_text(bot, SceneElement.OCR_EXPLORE_REALM_TICKET, screen)
        )
        if tickets is not None:
            state.tickets, state.ticket_cap = tickets
            updated.add("tickets")
        return updated

    if scene == Scene.REALM_RAID:
        tickets = parse_realm_tickets(
            _get_text(bot, SceneElement.OCR_REALM_RAID_TICKET, screen)
        )
        if tickets is not None:
            state.tickets, state.ticket_cap = tickets
            updated.add("tickets")
        return updated

    if scene == Scene.SHIKIGAMI_CHALLENGE:
        ct = _parse_int(
            _get_text(bot, SceneElement.OCR_SHIKIGAMI_CHALLENGE_TICKET, screen)
        )
        if ct is not None:
            state.challenge_tickets = ct
            updated.add("challenge_tickets")
        return updated

    if scene in (Scene.COURTYARD, Scene.EXPLORATION_STAGE):
        stamina = parse_stamina(_get_text(bot, SceneElement.OCR_STAMINA, screen))
        if stamina is not None:
            state.stamina = stamina
            updated.add("stamina")
        return updated

    if scene == Scene.SOUL_ZONE_DETAIL:
        active = (
            detect_active_soul_dungeon(screen)
            if isinstance(screen, np.ndarray)
            else None
        )
        if active is not SoulDungeon.SOUGENBI:
            stamina = parse_stamina(_get_text(bot, SceneElement.OCR_STAMINA, screen))
            if stamina is not None:
                state.stamina = stamina
                updated.add("stamina")
        if active in (SoulDungeon.OROCHI, SoulDungeon.HIMIKO, None):
            storage = parse_soul_storage(
                _get_text(bot, SceneElement.OCR_SOUL_STORAGE, screen)
            )
            if storage is not None:
                state.orochi_scales, state.orochi_scales_cap = storage
                updated.add("soul_orochi")
        if active in (SoulDungeon.OROCHI, None):
            gold = _parse_int(
                _get_text(bot, SceneElement.OCR_SOUL_GOLDEN_SCALES, screen)
            )
            if gold is not None:
                state.golden_scales = gold
                updated.add("soul_orochi")
        return updated

    if scene == Scene.AWAKENING_ZONE_DETAIL:
        stamina = parse_stamina(
            _get_text(bot, SceneElement.OCR_AWAKENING_STAMINA, screen)
        )
        if stamina is not None:
            state.stamina = stamina
            updated.add("stamina")
        active = (
            detect_active_awakening_dungeon(screen)
            if isinstance(screen, np.ndarray)
            else None
        )
        elem_key = (
            active.value
            if active is not None
            else (state.last_awakening_element or AwakeningDungeon.FIRE.value)
        )
        high = _parse_int(
            _get_text(bot, SceneElement.OCR_AWAKENING_MATERIAL_HIGH, screen)
        )
        mid = _parse_int(
            _get_text(bot, SceneElement.OCR_AWAKENING_MATERIAL_MID, screen)
        )
        low = _parse_int(
            _get_text(bot, SceneElement.OCR_AWAKENING_MATERIAL_LOW, screen)
        )
        if _update_awakening_state(state, elem_key, high, mid, low):
            updated.add(f"awakening:{elem_key}")
            updated.add("awakening:current")
        return updated

    return updated


def _wait_until_scene(
    bot: Any,
    expected: tuple[Scene, ...],
    *,
    sleep_fn: Callable[[float], None],
    timeout: float = 8.0,
) -> tuple[Scene, Any]:
    deadline = time.monotonic() + max(0.5, timeout)
    scene, screen = bot.detect_current_scene()
    while scene not in expected and time.monotonic() < deadline:
        sleep_fn(0.25)
        scene, screen = bot.detect_current_scene()
    return scene, screen


def _navigate(
    bot: Any,
    target: Scene,
    navigate_fn: Optional[Callable[[Scene], None]],
) -> None:
    if navigate_fn is not None:
        navigate_fn(target)
    else:
        bot.navigate_to(target)


def probe_resource_group(
    bot: Any,
    state: Any,
    group: str,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
    navigate_fn: Optional[Callable[[Scene], None]] = None,
    force: bool = False,
) -> set[str]:
    """智能按需探测指定资源分组：先读当前帧，若不可见再自动跳转到最小目标场景读取。"""
    scene, screen = bot.detect_current_scene()
    if scene == Scene.TITLE_SCREEN:
        _navigate(bot, Scene.COURTYARD, navigate_fn)
        scene, screen = bot.detect_current_scene()

    updated = read_visible_resources(bot, scene, screen, state)
    if not force and group in updated:
        return updated

    # 1. 体力 / 突破券 / 式神挑战券 -> 探索地图单帧可同时读取三者
    if group in ("stamina", "tickets", "challenge_tickets"):
        if scene != Scene.EXPLORATION_MAP:
            logger.info("[probe] 当前场景(%s)未读到 %s，自动跳转至探索地图探测", scene.name, group)
            _navigate(bot, Scene.EXPLORATION_MAP, navigate_fn)
            scene, screen = _wait_until_scene(
                bot, (Scene.EXPLORATION_MAP,), sleep_fn=sleep_fn
            )
        updated |= read_visible_resources(bot, scene, screen, state)
        return updated

    # 2. 紫蛇皮(御魂上限) / 金蛇皮(大蛇的逆鳞) -> 御魂·八岐大蛇详情页
    if group == "soul_orochi":
        if scene != Scene.SOUL_ZONE_DETAIL:
            logger.info("[probe] 当前场景(%s)未读到御魂蛇皮，自动跳转至八岐大蛇详情页探测", scene.name)
            if scene != Scene.SOUL_ZONE:
                _navigate(bot, Scene.SOUL_ZONE, navigate_fn)
                scene, screen = _wait_until_scene(
                    bot, (Scene.SOUL_ZONE, Scene.SOUL_ZONE_DETAIL), sleep_fn=sleep_fn
                )
            if scene == Scene.SOUL_ZONE:
                center, area = _SOUL_CARD_ZONES[SoulDungeon.OROCHI]
                bot.controller.click(center, area)
                sleep_fn(0.45)
                scene, screen = _wait_until_scene(
                    bot, (Scene.SOUL_ZONE_DETAIL,), sleep_fn=sleep_fn
                )
        if scene == Scene.SOUL_ZONE_DETAIL:
            active = (
                detect_active_soul_dungeon(screen)
                if isinstance(screen, np.ndarray)
                else None
            )
            if active is not None and active is not SoulDungeon.OROCHI:
                x1, y1, x2, y2 = _SOUL_TAB_ROIS[SoulDungeon.OROCHI]
                bot.controller.click(
                    Point((x1 + x2) // 2, (y1 + y2) // 2),
                    Size(max(20, (y2 - y1) // 2), max(16, (x2 - x1) // 2)),
                )
                sleep_fn(0.45)
                scene, screen = bot.detect_current_scene()
            updated |= read_visible_resources(bot, scene, screen, state)
        return updated

    # 3. 觉醒材料（火/风/水/雷麒麟）-> 觉醒材料详情页对应麒麟页签
    if group.startswith("awakening:"):
        target_key = group.split(":", 1)[1]
        if target_key == "current":
            target_key = state.last_awakening_element or AwakeningDungeon.FIRE.value
        dungeon = normalize_awakening_dungeon(target_key)

        if scene != Scene.AWAKENING_ZONE_DETAIL:
            logger.info(
                "[probe] 当前场景(%s)未读到%s觉醒材料，自动跳转至觉醒详情页探测",
                scene.name,
                dungeon.label,
            )
            if scene != Scene.AWAKENING_ZONE:
                _navigate(bot, Scene.AWAKENING_ZONE, navigate_fn)
                scene, screen = _wait_until_scene(
                    bot,
                    (Scene.AWAKENING_ZONE, Scene.AWAKENING_ZONE_DETAIL),
                    sleep_fn=sleep_fn,
                )
            if scene == Scene.AWAKENING_ZONE:
                center, area = _AWK_CARD_ZONES[dungeon]
                bot.controller.click(center, area)
                sleep_fn(0.45)
                scene, screen = _wait_until_scene(
                    bot, (Scene.AWAKENING_ZONE_DETAIL,), sleep_fn=sleep_fn
                )
        if scene == Scene.AWAKENING_ZONE_DETAIL:
            active = (
                detect_active_awakening_dungeon(screen)
                if isinstance(screen, np.ndarray)
                else None
            )
            if active is not None and active is not dungeon:
                x1, y1, x2, y2 = _AWK_TAB_ROIS[dungeon]
                bot.controller.click(
                    Point((x1 + x2) // 2, (y1 + y2) // 2),
                    Size(max(20, (y2 - y1) // 2), max(16, (x2 - x1) // 2)),
                )
                sleep_fn(0.45)
                scene, screen = bot.detect_current_scene()
            # 读取前确保即使无法通过亮度区分页签（如测试 mock），也写入目标麒麟
            state.last_awakening_element = dungeon.value
            updated |= read_visible_resources(bot, scene, screen, state)
        return updated

    return updated
