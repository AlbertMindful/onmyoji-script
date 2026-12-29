"""Script persistence (`ScriptStore`), built-in script loading, and config-to-DSL export."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any, Optional

from onmyoji.tasks import (
    AwakeningZoneConfig,
    EquipSoulsConfig,
    ExplorationConfig,
    RealmRaidConfig,
    SecretZoneConfig,
    ShikigamiChallengeConfig,
    SoulZoneConfig,
    WantedQuestsConfig,
)
from onmyoji.dsl_runtime.state import (
    DEFAULT_BUILTIN_SCRIPTS_DIR,
    DEFAULT_SCRIPTS_DIR,
    DEFAULT_SCRIPTS_FILE,
    SCRIPT_FILE_SUFFIXES,
    ScriptSyntaxError,
    logger,
)
from onmyoji.dsl_runtime.validator import validate_script

@dataclass
class CustomScript:
    """Persisted or built-in automation script."""

    name: str
    code: str
    source_path: Optional[Path] = None
    is_builtin: bool = False


def list_builtin_scripts(
    builtin_dir: Path = DEFAULT_BUILTIN_SCRIPTS_DIR,
) -> list[CustomScript]:
    """Load all built-in DSL source files from `src/onmyoji/builtin_scripts/`."""
    if not builtin_dir.exists():
        return []
    scripts: list[CustomScript] = []
    for fp in sorted(builtin_dir.rglob("*")):
        if not fp.is_file() or fp.suffix.lower() not in SCRIPT_FILE_SUFFIXES:
            continue
        code = fp.read_text(encoding="utf-8")
        if not code.strip():
            continue
        name = fp.relative_to(builtin_dir).with_suffix("").as_posix().strip()
        if not name:
            continue
        scripts.append(
            CustomScript(name=name, code=code, source_path=fp, is_builtin=True)
        )
    return scripts


def load_builtin_script(
    name: str,
    builtin_dir: Path = DEFAULT_BUILTIN_SCRIPTS_DIR,
) -> CustomScript:
    """Load a specific built-in DSL script by name (e.g. 'explore', 'realm_raid')."""
    clean = name.strip()
    for suffix in SCRIPT_FILE_SUFFIXES:
        candidate = builtin_dir / f"{clean}{suffix}"
        if candidate.is_file():
            return CustomScript(
                name=clean,
                code=candidate.read_text(encoding="utf-8"),
                source_path=candidate,
                is_builtin=True,
            )
    raise FileNotFoundError(
        f"Built-in DSL script {clean!r} not found in {builtin_dir}"
    )


def _default_script_resolver(name: str) -> Optional[str]:
    """Resolve a script name from user `configs/scripts/` first, then built-in DSL dir."""
    clean = name.strip()
    if not clean:
        return None
    for base_dir in (DEFAULT_SCRIPTS_DIR, DEFAULT_BUILTIN_SCRIPTS_DIR):
        for suffix in SCRIPT_FILE_SUFFIXES:
            candidate = base_dir / f"{clean}{suffix}"
            if candidate.is_file():
                try:
                    return candidate.read_text(encoding="utf-8")
                except OSError:
                    continue
    return None


def config_to_dsl_call(
    config: (
        ExplorationConfig
        | RealmRaidConfig
        | SoulZoneConfig
        | AwakeningZoneConfig
        | SecretZoneConfig
        | ShikigamiChallengeConfig
        | WantedQuestsConfig
        | EquipSoulsConfig
    ),
) -> tuple[str, dict[str, Any]]:
    """Convert any built-in task config dataclass into `(builtin_script_name, params)`."""
    if isinstance(config, ExplorationConfig):
        return (
            "explore",
            {
                "difficulty": "normal" if config.difficulty == "普通" else "hard",
                "chapters": config.max_chapters,
                "max_battles": config.max_battles,
                "max_stamina": config.max_stamina_consume,
                "min_stamina": config.min_stamina,
                "stop_on_full": config.stop_on_realm_tickets_full,
                "repeat": config.repeat_chapter,
                "buffs": (
                    [b.value for b in config.target_buffs]
                    if config.target_buffs
                    else None
                ),
                "buff_mode": config.buff_match_mode,
                "entry": (
                    (config.chapter_entry_point.x, config.chapter_entry_point.y)
                    if config.chapter_entry_point is not None
                    else None
                ),
                "exit_no_target": config.exit_when_no_target_monsters,
                "retries": config.action_retries,
                "enter_timeout": config.enter_timeout,
                "timeout": config.scene_wait_timeout,
                "preset_team": config.preset_team,
                "bonuses": [b.value for b in config.bonuses] or None,
            },
        )
    if isinstance(config, RealmRaidConfig):
        return (
            "realm_raid",
            {
                "rounds": config.max_rounds,
                "max_battles": config.max_battles,
                "max_attempts": config.max_attempts_per_target,
                "refresh_on_fail": config.refresh_on_target_failed,
                "auto_refresh": config.auto_refresh,
                "skip_failed": config.skip_failed_targets,
                "min_tickets": config.min_tickets,
                "retries": config.action_retries,
                "popup_timeout": config.attack_popup_timeout,
                "timeout": config.scene_wait_timeout,
                "preset_team": config.preset_team,
                "bonuses": [b.value for b in config.bonuses] or None,
            },
        )
    if isinstance(config, SoulZoneConfig):
        return (
            "soul_zone",
            {
                "dungeon": config.dungeon.value,
                "stage": config.stage,
                "max_battles": config.max_battles,
                "max_stamina": config.max_stamina_consume,
                "min_stamina": config.min_stamina,
                "stop_on_storage_full": config.stop_on_storage_full,
                "lock_team": config.ensure_team_locked,
                "auto_battle": config.ensure_auto_battle,
                "max_stage_scrolls": config.max_stage_scrolls,
                "retries": config.action_retries,
                "timeout": config.scene_wait_timeout,
                "preset_team": config.preset_team,
                "bonuses": [b.value for b in config.bonuses] or None,
            },
        )
    if isinstance(config, AwakeningZoneConfig):
        return (
            "awakening_zone",
            {
                "dungeon": config.dungeon.value,
                "stage": config.stage,
                "max_battles": config.max_battles,
                "max_stamina": config.max_stamina_consume,
                "min_stamina": config.min_stamina,
                "lock_team": config.ensure_team_locked,
                "auto_battle": config.ensure_auto_battle,
                "max_stage_scrolls": config.max_stage_scrolls,
                "retries": config.action_retries,
                "timeout": config.scene_wait_timeout,
                "preset_team": config.preset_team,
                "bonuses": [b.value for b in config.bonuses] or None,
            },
        )
    if isinstance(config, SecretZoneConfig):
        return (
            "secret_zone",
            {
                "zone_name": config.zone_name,
                "stage": config.stage,
                "max_battles": config.max_battles,
                "max_stamina": config.max_stamina_consume,
                "min_stamina": config.min_stamina,
                "stop_on_defeat": config.stop_on_defeat,
                "preset_team": config.preset_team,
            },
        )
    if isinstance(config, ShikigamiChallengeConfig):
        return (
            "shikigami_challenge",
            {
                "chapter_name": config.chapter_name,
                "shikigami_name": config.shikigami_name,
                "max_battles": config.max_battles,
                "min_tickets": config.min_tickets,
                "max_tickets": config.max_tickets_consume,
                "stop_on_defeat": config.stop_on_defeat,
                "preset_team": config.preset_team,
            },
        )
    if isinstance(config, WantedQuestsConfig):
        return (
            "wanted_quests",
            {
                "skip_demon_seal": config.skip_demon_seal,
                "allow_challenge_ticket": config.allow_challenge_ticket,
                "max_bounties": config.max_bounties,
                "max_battles": config.max_battles,
                "preset_team": config.preset_team,
            },
        )
    return (
        "equip_souls",
        {
            "team": config.team_name,
            "group": config.group_name,
            "return_after": config.return_after_equip,
            "max_group_scrolls": config.max_group_scrolls,
            "max_team_scrolls": config.max_team_scrolls,
            "retries": config.action_retries,
            "timeout": config.scene_wait_timeout,
        },
    )


class ScriptStore:
    """Loads and saves custom scripts from local JSON and/or a scripts directory (`configs/scripts/*.oas`)."""

    def __init__(
        self,
        path: Optional[Path] = DEFAULT_SCRIPTS_FILE,
        scripts_dir: Optional[Path] = None,
    ) -> None:
        self.path = path
        if scripts_dir is None and path == DEFAULT_SCRIPTS_FILE:
            self.scripts_dir: Optional[Path] = DEFAULT_SCRIPTS_DIR
        else:
            self.scripts_dir = scripts_dir
        self._scripts: dict[str, CustomScript] = {}
        self._json_names: set[str] = set()
        self._last_signature: tuple[tuple[str, int, int], ...] = ()
        self.load()

    def _iter_script_files(self) -> list[Path]:
        if self.scripts_dir is None or not self.scripts_dir.exists():
            return []
        files: list[Path] = []
        for p in sorted(self.scripts_dir.rglob("*")):
            if p.is_file() and p.suffix.lower() in SCRIPT_FILE_SUFFIXES:
                files.append(p)
        return files

    def _compute_signature(self) -> tuple[tuple[str, int, int], ...]:
        entries: list[tuple[str, int, int]] = []
        if self.path is not None and self.path.exists():
            try:
                st = self.path.stat()
                entries.append((str(self.path), st.st_mtime_ns, st.st_size))
            except OSError:
                pass
        for fp in self._iter_script_files():
            try:
                st = fp.stat()
                entries.append((str(fp), st.st_mtime_ns, st.st_size))
            except OSError:
                pass
        return tuple(entries)

    def load(self) -> list[CustomScript]:
        self._scripts.clear()
        self._json_names.clear()
        if self.path is not None and self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception as exc:
                logger.warning("Failed to load custom scripts (%s): %s", self.path, exc)
                raw = None
            if isinstance(raw, list):
                for item in raw:
                    if isinstance(item, dict) and item.get("name") and item.get("code"):
                        name = str(item["name"]).strip()
                        self._scripts[name] = CustomScript(
                            name=name, code=str(item["code"]), source_path=None
                        )
                        self._json_names.add(name)

        if self.scripts_dir is not None and self.scripts_dir.exists():
            for fp in self._iter_script_files():
                try:
                    code = fp.read_text(encoding="utf-8")
                except Exception as exc:
                    logger.warning("Failed to read DSL script file (%s): %s", fp, exc)
                    continue
                if not code.strip():
                    continue
                rel = fp.relative_to(self.scripts_dir).with_suffix("").as_posix()
                name = rel.strip()
                if not name:
                    continue
                self._scripts[name] = CustomScript(
                    name=name, code=code, source_path=fp
                )

        self._last_signature = self._compute_signature()
        return self.list_all()

    def reload_if_changed(self) -> bool:
        """Reload scripts if JSON or any file in `scripts_dir` changed on disk."""
        sig = self._compute_signature()
        if sig == self._last_signature:
            return False
        self.load()
        return True

    def _persist(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = [
            {"name": s.name, "code": s.code}
            for s in self._scripts.values()
            if s.source_path is None or s.name in self._json_names
        ]
        self.path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def list_all(self) -> list[CustomScript]:
        return list(self._scripts.values())

    def get(self, name: str) -> Optional[CustomScript]:
        return self._scripts.get(name)

    def save(self, name: str, code: str) -> CustomScript:
        clean_name = name.strip()
        if not clean_name:
            raise ScriptSyntaxError("Script name cannot be empty")
        validate_script(code)
        existing = self._scripts.get(clean_name)
        source_path = existing.source_path if existing is not None else None
        if source_path is not None:
            source_path.parent.mkdir(parents=True, exist_ok=True)
            source_path.write_text(code, encoding="utf-8")
        else:
            self._json_names.add(clean_name)
        script = CustomScript(name=clean_name, code=code, source_path=source_path)
        self._scripts[clean_name] = script
        self._persist()
        self._last_signature = self._compute_signature()
        return script

    def delete(self, name: str) -> bool:
        if name in self._scripts:
            script = self._scripts.pop(name)
            if script.source_path is not None and script.source_path.exists():
                try:
                    script.source_path.unlink()
                except OSError as exc:
                    logger.warning("Failed to delete script file (%s): %s", script.source_path, exc)
            self._json_names.discard(name)
            self._persist()
            self._last_signature = self._compute_signature()
            return True
        return False

