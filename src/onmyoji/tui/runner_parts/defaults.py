"""Default task config factory builders."""


from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
import enum
import inspect
import logging
import threading
import time
import traceback
from typing import Any, Callable, Literal, Optional, Union
import uuid

from onmyoji.bot import Bot
from onmyoji.debug_recorder import ABNORMAL_STOP_REASONS, DebugFlightRecorder
from onmyoji.device import (
    ensure_game_running,
    launch_game_app,
    shutdown_emulator,
    stop_game_app,
)
from onmyoji.dsl import (
    ScriptInterpreter,
    ScriptState,
    config_to_dsl_call,
    load_builtin_script,
)
from onmyoji.exceptions import TargetNotNavigatedError
from onmyoji.humanizer import (
    CircuitBreakerTrippedError,
    DailyLimitReachedError,
    HumanBehaviorGuard,
    perturb_independent_tasks,
    pick_intro_skip_click_zone,
)
from onmyoji.scheduler import (
    AutoScheduleManager,
    ScheduleProfile,
    normalize_schedule_profile,
)
from onmyoji.trajectory import ClickSample, sample_click
from onmyoji.logger import DEFAULT_DATE_FORMAT, DEFAULT_FORMAT, get_logger
import numpy as np

from onmyoji.tasks.exploration import DEFAULT_BATTLE_TIMING_CACHE
from onmyoji.tasks import (
    AwakeningDungeon,
    AwakeningZoneConfig,
    AwakeningZoneRunner,
    AwakeningZoneStats,
    BonusInput,
    BonusManager,
    EquipSoulsConfig,
    EquipSoulsRunner,
    EquipSoulsStats,
    EquipSoulsStopReason,
    ExplorationConfig,
    ExplorationRunner,
    ExplorationStats,
    MailClaimer,
    MonsterBuff,
    RealmRaidConfig,
    RealmRaidRunner,
    RealmRaidStats,
    SecretZoneConfig,
    SecretZoneRunner,
    SecretZoneStats,
    ShikigamiChallengeConfig,
    ShikigamiChallengeRunner,
    ShikigamiChallengeStats,
    SoulDungeon,
    SoulZoneConfig,
    SoulZoneRunner,
    SoulZoneStats,
    WantedQuestsConfig,
    WantedQuestsRunner,
    WantedQuestsStats,
    format_bonuses,
    normalize_awakening_dungeon,
    normalize_bonuses,
    normalize_soul_dungeon,
    probe_resource_group,
)
from onmyoji.types.scene import Scene
from onmyoji.types.types import Point, Size

logger = get_logger(__name__)
from onmyoji.tui.runner_parts.models import *

def build_default_exploration_config(
    *,
    difficulty: Literal["困难", "普通"] = "困难",
    max_chapters: int = 2,
    target_buffs: Optional[tuple[MonsterBuff, ...]] = None,
    stop_on_realm_tickets_full: bool = True,
    max_stamina_consume: Optional[int] = None,
    buff_match_mode: Literal["any", "all"] = "any",
    chapter_entry_point: Optional[Point] = Point(1450, 635),
    max_battles: int = 0,
    min_stamina: int = 3,
    repeat_chapter: bool = True,
    exit_when_no_target_monsters: bool = True,
    action_retries: int = 4,
    scene_wait_timeout: float = 30.0,
    preset_team: str = "",
    bonuses: BonusInput = (),
) -> ExplorationConfig:
    """构造 TUI 探索任务配置。"""
    return ExplorationConfig(
        difficulty=difficulty,
        repeat_chapter=repeat_chapter,
        chapter_entry_point=chapter_entry_point,
        max_chapters=max_chapters,
        max_battles=max_battles,
        max_stamina_consume=max_stamina_consume,
        min_stamina=min_stamina,
        stop_on_realm_tickets_full=stop_on_realm_tickets_full,
        target_buffs=target_buffs or None,
        buff_match_mode=buff_match_mode,
        exit_when_no_target_monsters=exit_when_no_target_monsters,
        action_retries=action_retries,
        enter_timeout=scene_wait_timeout,
        scene_wait_timeout=scene_wait_timeout,
        preset_team=preset_team.strip(),
        bonuses=normalize_bonuses(bonuses),
    )


def build_default_realm_config(
    *,
    max_rounds: int = 0,
    max_attempts_per_target: int = 2,
    refresh_on_target_failed: bool = True,
    min_tickets: int = 1,
    max_battles: int = 0,
    auto_refresh: bool = True,
    skip_failed_targets: bool = True,
    action_retries: int = 4,
    attack_popup_timeout: float = 12.0,
    scene_wait_timeout: float = 30.0,
    preset_team: str = "",
    bonuses: BonusInput = (),
) -> RealmRaidConfig:
    """构造 TUI 结界突破任务配置。"""
    return RealmRaidConfig(
        max_battles=max_battles,
        max_rounds=max_rounds,
        min_tickets=min_tickets,
        auto_refresh=auto_refresh,
        max_attempts_per_target=max_attempts_per_target,
        refresh_on_target_failed=refresh_on_target_failed,
        skip_failed_targets=skip_failed_targets,
        action_retries=action_retries,
        attack_popup_timeout=attack_popup_timeout,
        scene_wait_timeout=scene_wait_timeout,
        preset_team=preset_team.strip(),
        bonuses=normalize_bonuses(bonuses),
    )


def build_default_equip_souls_config(
    *,
    team_name: str = "",
    group_name: str = "",
    return_after_equip: bool = True,
    max_group_scrolls: int = 4,
    max_team_scrolls: int = 6,
    action_retries: int = 3,
    scene_wait_timeout: float = 15.0,
) -> EquipSoulsConfig:
    """构造 TUI 装备御魂任务配置。"""
    return EquipSoulsConfig(
        team_name=team_name.strip(),
        group_name=group_name.strip(),
        return_after_equip=return_after_equip,
        max_group_scrolls=max_group_scrolls,
        max_team_scrolls=max_team_scrolls,
        action_retries=action_retries,
        scene_wait_timeout=scene_wait_timeout,
    )


def build_default_soul_zone_config(
    *,
    dungeon: Union[SoulDungeon, str] = SoulDungeon.OROCHI,
    stage: str = "",
    max_battles: int = 20,
    max_stamina_consume: Optional[int] = None,
    min_stamina: int = 12,
    stop_on_storage_full: bool = True,
    ensure_team_locked: bool = True,
    ensure_auto_battle: bool = True,
    max_stage_scrolls: int = 5,
    action_retries: int = 4,
    scene_wait_timeout: float = 25.0,
    preset_team: str = "",
    bonuses: BonusInput = (),
) -> SoulZoneConfig:
    """构造 TUI 御魂副本任务配置。"""
    parsed_dungeon = normalize_soul_dungeon(dungeon)
    resolved_stage = stage.strip() or parsed_dungeon.default_stage
    return SoulZoneConfig(
        dungeon=parsed_dungeon,
        stage=resolved_stage,
        max_battles=max(0, max_battles),
        max_stamina_consume=max_stamina_consume,
        min_stamina=max(0, min_stamina),
        stop_on_storage_full=stop_on_storage_full,
        ensure_team_locked=ensure_team_locked,
        ensure_auto_battle=ensure_auto_battle,
        max_stage_scrolls=max(0, max_stage_scrolls),
        action_retries=max(1, action_retries),
        scene_wait_timeout=max(1.0, scene_wait_timeout),
        preset_team=preset_team.strip(),
        bonuses=normalize_bonuses(bonuses),
    )


def build_default_awakening_zone_config(
    *,
    dungeon: Union[AwakeningDungeon, str] = AwakeningDungeon.FIRE,
    stage: str = "拾层",
    max_battles: int = 20,
    max_stamina_consume: Optional[int] = None,
    min_stamina: int = 6,
    ensure_team_locked: bool = True,
    ensure_auto_battle: bool = True,
    max_stage_scrolls: int = 4,
    action_retries: int = 4,
    scene_wait_timeout: float = 25.0,
    preset_team: str = "",
    bonuses: BonusInput = (),
) -> AwakeningZoneConfig:
    """构造 TUI 觉醒材料副本任务配置。"""
    parsed_dungeon = normalize_awakening_dungeon(dungeon)
    resolved_stage = stage.strip() or "拾层"
    return AwakeningZoneConfig(
        dungeon=parsed_dungeon,
        stage=resolved_stage,
        max_battles=max(0, max_battles),
        max_stamina_consume=max_stamina_consume,
        min_stamina=max(0, min_stamina),
        ensure_team_locked=ensure_team_locked,
        ensure_auto_battle=ensure_auto_battle,
        max_stage_scrolls=max(0, max_stage_scrolls),
        action_retries=max(1, action_retries),
        scene_wait_timeout=max(1.0, scene_wait_timeout),
        preset_team=preset_team.strip(),
        bonuses=normalize_bonuses(bonuses),
    )


def build_default_secret_zone_config(
    *,
    zone_name: str = "",
    stage: str = "",
    max_battles: int = 10,
    max_stamina_consume: Optional[int] = None,
    min_stamina: int = 3,
    stop_on_defeat: bool = True,
    preset_team: str = "",
) -> SecretZoneConfig:
    """构造 TUI 秘闻副本任务配置。"""
    return SecretZoneConfig(
        zone_name=zone_name.strip(),
        stage=stage.strip(),
        max_battles=max(0, max_battles),
        max_stamina_consume=max_stamina_consume,
        min_stamina=max(0, min_stamina),
        stop_on_defeat=stop_on_defeat,
        preset_team=preset_team.strip(),
    )


def build_default_shikigami_challenge_config(
    *,
    chapter_name: str = "",
    shikigami_name: str = "",
    max_battles: int = 1,
    min_tickets: int = 1,
    max_tickets_consume: Optional[int] = None,
    stop_on_defeat: bool = True,
    preset_team: str = "",
) -> ShikigamiChallengeConfig:
    """构造 TUI 式神挑战任务配置。"""
    return ShikigamiChallengeConfig(
        chapter_name=chapter_name.strip(),
        shikigami_name=shikigami_name.strip(),
        max_battles=max(0, max_battles),
        min_tickets=max(0, min_tickets),
        max_tickets_consume=max_tickets_consume,
        stop_on_defeat=stop_on_defeat,
        preset_team=preset_team.strip(),
    )


def build_default_wanted_quests_config(
    *,
    skip_demon_seal: bool = True,
    allow_challenge_ticket: bool = True,
    max_bounties: int = 4,
    max_battles: int = 0,
    preset_team: str = "",
) -> WantedQuestsConfig:
    """构造 TUI 悬赏封印任务配置。"""
    return WantedQuestsConfig(
        skip_demon_seal=skip_demon_seal,
        allow_challenge_ticket=allow_challenge_ticket,
        max_bounties=max(1, max_bounties),
        max_battles=max(0, max_battles),
        preset_team=preset_team.strip(),
    )
