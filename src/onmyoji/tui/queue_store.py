"""TUI 执行顺序队列持久化存储（本地 JSON，原子写入）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal, Optional, Sequence

from onmyoji.logger import get_logger
from onmyoji.scheduler import ScheduleProfile, normalize_schedule_profile
from onmyoji.tasks import (
    AwakeningDungeon,
    AwakeningZoneConfig,
    EquipSoulsConfig,
    ExplorationConfig,
    MonsterBuff,
    RealmRaidConfig,
    SecretZoneConfig,
    ShikigamiChallengeConfig,
    SoulDungeon,
    SoulZoneConfig,
    WantedQuestsConfig,
    normalize_awakening_dungeon,
    normalize_bonuses,
)
from onmyoji.tui.runner import ConfigMode, CustomScriptConfig, QueuedTask, TaskType
from onmyoji.types.types import Point

logger = get_logger("tui.queue_store")

DEFAULT_QUEUE_FILE = Path("configs") / "tui_queue.json"


def _serialize_queued_task(task: QueuedTask) -> dict[str, Any]:
    if isinstance(task.config, CustomScriptConfig):
        cfg_data: dict[str, Any] = {
            "name": task.config.name,
            "code": task.config.code,
        }
    elif isinstance(task.config, EquipSoulsConfig):
        cfg = task.config
        cfg_data = {
            "team_name": cfg.team_name,
            "group_name": cfg.group_name,
            "return_after_equip": cfg.return_after_equip,
            "max_group_scrolls": cfg.max_group_scrolls,
            "max_team_scrolls": cfg.max_team_scrolls,
            "action_retries": cfg.action_retries,
            "scene_wait_timeout": cfg.scene_wait_timeout,
        }
    elif isinstance(task.config, SoulZoneConfig):
        cfg = task.config
        cfg_data = {
            "dungeon": cfg.dungeon.value,
            "stage": cfg.stage,
            "max_battles": cfg.max_battles,
            "max_stamina_consume": cfg.max_stamina_consume,
            "min_stamina": cfg.min_stamina,
            "stop_on_storage_full": cfg.stop_on_storage_full,
            "ensure_team_locked": cfg.ensure_team_locked,
            "ensure_auto_battle": cfg.ensure_auto_battle,
            "action_retries": cfg.action_retries,
            "scene_wait_timeout": cfg.scene_wait_timeout,
            "preset_team": cfg.preset_team,
            "bonuses": [b.value for b in cfg.bonuses],
        }
    elif isinstance(task.config, AwakeningZoneConfig):
        cfg = task.config
        cfg_data = {
            "dungeon": cfg.dungeon.value,
            "stage": cfg.stage,
            "max_battles": cfg.max_battles,
            "max_stamina_consume": cfg.max_stamina_consume,
            "min_stamina": cfg.min_stamina,
            "ensure_team_locked": cfg.ensure_team_locked,
            "ensure_auto_battle": cfg.ensure_auto_battle,
            "max_stage_scrolls": cfg.max_stage_scrolls,
            "action_retries": cfg.action_retries,
            "scene_wait_timeout": cfg.scene_wait_timeout,
            "preset_team": cfg.preset_team,
            "bonuses": [b.value for b in cfg.bonuses],
        }
    elif isinstance(task.config, SecretZoneConfig):
        cfg = task.config
        cfg_data = {
            "zone_name": cfg.zone_name,
            "stage": cfg.stage,
            "max_battles": cfg.max_battles,
            "max_stamina_consume": cfg.max_stamina_consume,
            "min_stamina": cfg.min_stamina,
            "stop_on_defeat": cfg.stop_on_defeat,
            "preset_team": cfg.preset_team,
        }
    elif isinstance(task.config, ShikigamiChallengeConfig):
        cfg = task.config
        cfg_data = {
            "chapter_name": cfg.chapter_name,
            "shikigami_name": cfg.shikigami_name,
            "max_battles": cfg.max_battles,
            "min_tickets": cfg.min_tickets,
            "max_tickets_consume": cfg.max_tickets_consume,
            "stop_on_defeat": cfg.stop_on_defeat,
            "preset_team": cfg.preset_team,
        }
    elif isinstance(task.config, WantedQuestsConfig):
        cfg = task.config
        cfg_data = {
            "skip_demon_seal": cfg.skip_demon_seal,
            "allow_challenge_ticket": cfg.allow_challenge_ticket,
            "max_bounties": cfg.max_bounties,
            "max_battles": cfg.max_battles,
            "preset_team": cfg.preset_team,
        }
    elif isinstance(task.config, ExplorationConfig):
        cfg = task.config
        cfg_data = {
            "difficulty": cfg.difficulty,
            "repeat_chapter": cfg.repeat_chapter,
            "chapter_entry_point": (
                [cfg.chapter_entry_point.x, cfg.chapter_entry_point.y]
                if cfg.chapter_entry_point is not None
                else None
            ),
            "max_chapters": cfg.max_chapters,
            "max_battles": cfg.max_battles,
            "max_stamina_consume": cfg.max_stamina_consume,
            "min_stamina": cfg.min_stamina,
            "stop_on_realm_tickets_full": cfg.stop_on_realm_tickets_full,
            "target_buffs": (
                [b.value for b in cfg.target_buffs] if cfg.target_buffs else None
            ),
            "buff_match_mode": cfg.buff_match_mode,
            "exit_when_no_target_monsters": cfg.exit_when_no_target_monsters,
            "action_retries": cfg.action_retries,
            "enter_timeout": cfg.enter_timeout,
            "scene_wait_timeout": cfg.scene_wait_timeout,
            "preset_team": cfg.preset_team,
            "bonuses": [b.value for b in cfg.bonuses],
        }
    else:
        cfg = task.config
        cfg_data = {
            "max_battles": cfg.max_battles,
            "max_rounds": cfg.max_rounds,
            "min_tickets": cfg.min_tickets,
            "auto_refresh": cfg.auto_refresh,
            "max_attempts_per_target": cfg.max_attempts_per_target,
            "refresh_on_target_failed": cfg.refresh_on_target_failed,
            "skip_failed_targets": cfg.skip_failed_targets,
            "action_retries": cfg.action_retries,
            "attack_popup_timeout": cfg.attack_popup_timeout,
            "scene_wait_timeout": cfg.scene_wait_timeout,
            "preset_team": cfg.preset_team,
            "bonuses": [b.value for b in cfg.bonuses],
        }
    return {
        "task_type": task.task_type.value,
        "config_mode": task.config_mode.value,
        "config": cfg_data,
    }


def _deserialize_queued_task(
    item: dict[str, Any],
    *,
    script_store: Optional[Any] = None,
) -> Optional[QueuedTask]:
    try:
        task_type = TaskType(item["task_type"])
        mode_raw = item.get("config_mode", ConfigMode.SIMPLE.value)
        mode = ConfigMode(mode_raw)
        cfg_data = item.get("config")
        if not isinstance(cfg_data, dict):
            return None

        if task_type is TaskType.CUSTOM_SCRIPT:
            name = str(cfg_data.get("name", "")).strip()
            code = str(cfg_data.get("code", ""))
            if not name:
                return None
            # 若脚本库中存在同名脚本，自动同步最新保存的代码
            if script_store is not None:
                latest = script_store.get(name)
                if latest is not None:
                    code = latest.code
            if not code.strip():
                return None
            return QueuedTask(
                task_type=TaskType.CUSTOM_SCRIPT,
                config=CustomScriptConfig(name=name, code=code),
                config_mode=ConfigMode.SIMPLE,
            )

        if task_type is TaskType.EQUIP_SOULS:
            ecfg = EquipSoulsConfig(
                team_name=str(cfg_data.get("team_name", "")).strip(),
                group_name=str(cfg_data.get("group_name", "")).strip(),
                return_after_equip=bool(cfg_data.get("return_after_equip", True)),
                max_group_scrolls=max(0, int(cfg_data.get("max_group_scrolls", 4))),
                max_team_scrolls=max(0, int(cfg_data.get("max_team_scrolls", 6))),
                action_retries=max(1, int(cfg_data.get("action_retries", 3))),
                scene_wait_timeout=float(cfg_data.get("scene_wait_timeout", 15.0)),
            )
            if not ecfg.team_name:
                return None
            return QueuedTask(
                task_type=TaskType.EQUIP_SOULS,
                config=ecfg,
                config_mode=mode,
            )

        if task_type is TaskType.SOUL_ZONE:
            dungeon = SoulDungeon(str(cfg_data.get("dungeon", SoulDungeon.OROCHI.value)))
            max_stamina_raw = cfg_data.get("max_stamina_consume")
            scfg = SoulZoneConfig(
                dungeon=dungeon,
                stage=str(cfg_data.get("stage", dungeon.default_stage)).strip() or dungeon.default_stage,
                max_battles=max(0, int(cfg_data.get("max_battles", 20))),
                max_stamina_consume=(
                    int(max_stamina_raw) if max_stamina_raw is not None else None
                ),
                min_stamina=max(0, int(cfg_data.get("min_stamina", 12))),
                stop_on_storage_full=bool(cfg_data.get("stop_on_storage_full", True)),
                ensure_team_locked=bool(cfg_data.get("ensure_team_locked", True)),
                ensure_auto_battle=bool(cfg_data.get("ensure_auto_battle", True)),
                action_retries=max(1, int(cfg_data.get("action_retries", 4))),
                scene_wait_timeout=float(cfg_data.get("scene_wait_timeout", 25.0)),
                preset_team=str(cfg_data.get("preset_team", "") or "").strip(),
                bonuses=normalize_bonuses(cfg_data.get("bonuses")),
            )
            return QueuedTask(
                task_type=TaskType.SOUL_ZONE,
                config=scfg,
                config_mode=mode,
            )

        if task_type is TaskType.AWAKENING_ZONE:
            dungeon = normalize_awakening_dungeon(
                str(cfg_data.get("dungeon", AwakeningDungeon.FIRE.value))
            )
            max_stamina_raw = cfg_data.get("max_stamina_consume")
            acfg = AwakeningZoneConfig(
                dungeon=dungeon,
                stage=str(cfg_data.get("stage", "拾层")).strip() or "拾层",
                max_battles=max(0, int(cfg_data.get("max_battles", 20))),
                max_stamina_consume=(
                    int(max_stamina_raw) if max_stamina_raw is not None else None
                ),
                min_stamina=max(0, int(cfg_data.get("min_stamina", 6))),
                ensure_team_locked=bool(cfg_data.get("ensure_team_locked", True)),
                ensure_auto_battle=bool(cfg_data.get("ensure_auto_battle", True)),
                max_stage_scrolls=max(0, int(cfg_data.get("max_stage_scrolls", 4))),
                action_retries=max(1, int(cfg_data.get("action_retries", 4))),
                scene_wait_timeout=float(cfg_data.get("scene_wait_timeout", 25.0)),
                preset_team=str(cfg_data.get("preset_team", "") or "").strip(),
                bonuses=normalize_bonuses(cfg_data.get("bonuses")),
            )
            return QueuedTask(
                task_type=TaskType.AWAKENING_ZONE,
                config=acfg,
                config_mode=mode,
            )

        if task_type is TaskType.SECRET_ZONE:
            max_stamina_raw = cfg_data.get("max_stamina_consume")
            sz_cfg = SecretZoneConfig(
                zone_name=str(cfg_data.get("zone_name", "") or "").strip(),
                stage=str(cfg_data.get("stage", "") or "").strip(),
                max_battles=max(0, int(cfg_data.get("max_battles", 10))),
                max_stamina_consume=(
                    int(max_stamina_raw) if max_stamina_raw is not None else None
                ),
                min_stamina=max(0, int(cfg_data.get("min_stamina", 3))),
                stop_on_defeat=bool(cfg_data.get("stop_on_defeat", True)),
                preset_team=str(cfg_data.get("preset_team", "") or "").strip(),
            )
            return QueuedTask(
                task_type=TaskType.SECRET_ZONE,
                config=sz_cfg,
                config_mode=mode,
            )

        if task_type is TaskType.SHIKIGAMI_CHALLENGE:
            max_tickets_raw = cfg_data.get("max_tickets_consume")
            sc_cfg = ShikigamiChallengeConfig(
                chapter_name=str(cfg_data.get("chapter_name", "") or "").strip(),
                shikigami_name=str(cfg_data.get("shikigami_name", "") or "").strip(),
                max_battles=max(0, int(cfg_data.get("max_battles", 1))),
                min_tickets=max(0, int(cfg_data.get("min_tickets", 1))),
                max_tickets_consume=(
                    int(max_tickets_raw) if max_tickets_raw is not None else None
                ),
                stop_on_defeat=bool(cfg_data.get("stop_on_defeat", True)),
                preset_team=str(cfg_data.get("preset_team", "") or "").strip(),
            )
            return QueuedTask(
                task_type=TaskType.SHIKIGAMI_CHALLENGE,
                config=sc_cfg,
                config_mode=mode,
            )

        if task_type is TaskType.WANTED_QUESTS:
            wq_cfg = WantedQuestsConfig(
                skip_demon_seal=bool(cfg_data.get("skip_demon_seal", True)),
                allow_challenge_ticket=bool(cfg_data.get("allow_challenge_ticket", True)),
                max_bounties=max(1, int(cfg_data.get("max_bounties", 4))),
                max_battles=max(0, int(cfg_data.get("max_battles", 0))),
                preset_team=str(cfg_data.get("preset_team", "") or "").strip(),
            )
            return QueuedTask(
                task_type=TaskType.WANTED_QUESTS,
                config=wq_cfg,
                config_mode=mode,
            )

        if task_type is TaskType.EXPLORATION:
            diff: Literal["困难", "普通"] = (
                "普通" if cfg_data.get("difficulty") == "普通" else "困难"
            )
            raw_entry = cfg_data.get("chapter_entry_point")
            entry_pt = (
                Point(int(raw_entry[0]), int(raw_entry[1]))
                if isinstance(raw_entry, list) and len(raw_entry) == 2
                else None
            )
            raw_buffs = cfg_data.get("target_buffs")
            buffs: Optional[tuple[MonsterBuff, ...]] = None
            if isinstance(raw_buffs, list) and raw_buffs:
                buffs = tuple(MonsterBuff(b) for b in raw_buffs)
            buff_mode: Literal["any", "all"] = (
                "all" if cfg_data.get("buff_match_mode") == "all" else "any"
            )
            max_stamina_raw = cfg_data.get("max_stamina_consume")
            cfg = ExplorationConfig(
                difficulty=diff,
                repeat_chapter=bool(cfg_data.get("repeat_chapter", True)),
                chapter_entry_point=entry_pt,
                max_chapters=max(0, int(cfg_data.get("max_chapters", 2))),
                max_battles=max(0, int(cfg_data.get("max_battles", 0))),
                max_stamina_consume=(
                    int(max_stamina_raw) if max_stamina_raw is not None else None
                ),
                min_stamina=max(0, int(cfg_data.get("min_stamina", 3))),
                stop_on_realm_tickets_full=bool(
                    cfg_data.get("stop_on_realm_tickets_full", True)
                ),
                target_buffs=buffs,
                buff_match_mode=buff_mode,
                exit_when_no_target_monsters=bool(
                    cfg_data.get("exit_when_no_target_monsters", True)
                ),
                action_retries=max(1, int(cfg_data.get("action_retries", 4))),
                enter_timeout=float(cfg_data.get("enter_timeout", 30.0)),
                scene_wait_timeout=float(cfg_data.get("scene_wait_timeout", 30.0)),
                preset_team=str(cfg_data.get("preset_team", "") or "").strip(),
                bonuses=normalize_bonuses(cfg_data.get("bonuses")),
            )
            return QueuedTask(
                task_type=TaskType.EXPLORATION,
                config=cfg,
                config_mode=mode,
            )

        rcfg = RealmRaidConfig(
            max_battles=max(0, int(cfg_data.get("max_battles", 0))),
            max_rounds=max(0, int(cfg_data.get("max_rounds", 0))),
            min_tickets=max(0, int(cfg_data.get("min_tickets", 1))),
            auto_refresh=bool(cfg_data.get("auto_refresh", True)),
            max_attempts_per_target=max(
                1, int(cfg_data.get("max_attempts_per_target", 2))
            ),
            refresh_on_target_failed=bool(
                cfg_data.get("refresh_on_target_failed", True)
            ),
            skip_failed_targets=bool(cfg_data.get("skip_failed_targets", True)),
            action_retries=max(1, int(cfg_data.get("action_retries", 4))),
            attack_popup_timeout=float(cfg_data.get("attack_popup_timeout", 12.0)),
            scene_wait_timeout=float(cfg_data.get("scene_wait_timeout", 30.0)),
            preset_team=str(cfg_data.get("preset_team", "") or "").strip(),
            bonuses=normalize_bonuses(cfg_data.get("bonuses")),
        )
        return QueuedTask(
            task_type=TaskType.REALM_RAID,
            config=rcfg,
            config_mode=mode,
        )
    except Exception as exc:
        logger.warning("跳过无法反序列化的队列任务条目: %s", exc)
        return None


class QueueStore:
    """持久化 TUI 执行顺序队列与「完后回庭院」开关到本地 JSON 文件。"""

    def __init__(self, path: Optional[Path] = DEFAULT_QUEUE_FILE) -> None:
        self.path = path

    def load(
        self, *, script_store: Optional[Any] = None
    ) -> tuple[list[QueuedTask], bool]:
        """读取已保存的执行队列与完后回庭院开关；文件不存在或损坏时返回默认值。"""
        if self.path is None or not self.path.exists():
            return [], True
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("读取执行顺序配置失败 (%s): %s", self.path, exc)
            return [], True
        if not isinstance(raw, dict):
            return [], True

        return_to_courtyard = bool(raw.get("return_to_courtyard", True))
        tasks: list[QueuedTask] = []
        raw_tasks = raw.get("tasks", [])
        if isinstance(raw_tasks, list):
            for item in raw_tasks:
                if isinstance(item, dict):
                    task = _deserialize_queued_task(item, script_store=script_store)
                    if task is not None:
                        tasks.append(task)
        return tasks, return_to_courtyard

    def load_schedule_profile(self) -> ScheduleProfile:
        """读取已保存的托管节奏档位（默认 AUTO）。"""
        if self.path is None or not self.path.exists():
            return ScheduleProfile.AUTO
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return ScheduleProfile.AUTO
        if not isinstance(raw, dict):
            return ScheduleProfile.AUTO
        return normalize_schedule_profile(raw.get("schedule_profile"))

    def save(
        self,
        tasks: Sequence[QueuedTask],
        *,
        return_to_courtyard: bool = True,
        schedule_profile: Optional[ScheduleProfile] = None,
    ) -> None:
        """将当前执行顺序队列与托管节奏档位原子写入本地 JSON 文件。"""
        if self.path is None:
            return
        resolved_profile = (
            schedule_profile
            if schedule_profile is not None
            else self.load_schedule_profile()
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "return_to_courtyard": bool(return_to_courtyard),
            "schedule_profile": resolved_profile.value,
            "tasks": [_serialize_queued_task(t) for t in tasks],
        }
        tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp_path.replace(self.path)
