"""探索副本自动化任务公共入口（具体实现拆分为 exploration_parts/）。"""

from __future__ import annotations

from onmyoji.tasks.exploration_parts import models as _models
from onmyoji.tasks.exploration_parts import runner as _runner
from onmyoji.tasks.exploration_parts import vision as _vision

from onmyoji.tasks.exploration_parts.models import (
    DEFAULT_BATTLE_TIMING_CACHE,
    AdaptiveBattleTimer,
    ExplorationConfig,
    ExplorationStats,
    MonsterBuff,
    MonsterCandidate,
    StopReason,
    load_cached_battle_duration,
    save_cached_battle_duration,
)
from onmyoji.tasks.exploration_parts.vision import (
    detect_monsters_with_buffs,
    detect_reward_realm_tickets,
    find_all_battle_icons,
    find_all_boss_icons,
    find_all_chest_icons,
    parse_realm_tickets,
    parse_stamina,
)
from onmyoji.tasks.exploration_parts.runner import ExplorationRunner

__all__ = [
    "DEFAULT_BATTLE_TIMING_CACHE",
    "AdaptiveBattleTimer",
    "ExplorationConfig",
    "ExplorationRunner",
    "ExplorationStats",
    "MonsterBuff",
    "MonsterCandidate",
    "StopReason",
    "detect_monsters_with_buffs",
    "detect_reward_realm_tickets",
    "find_all_battle_icons",
    "find_all_boss_icons",
    "find_all_chest_icons",
    "load_cached_battle_duration",
    "parse_realm_tickets",
    "parse_stamina",
    "save_cached_battle_duration",
]


def __getattr__(name: str):
    for mod in (_runner, _vision, _models):
        if hasattr(mod, name):
            return getattr(mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
