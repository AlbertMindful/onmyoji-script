"""ExplorationRunner state machine and humanized battle/boss/navigation loop."""

from __future__ import annotations

from dataclasses import dataclass, field
import enum
import json
from pathlib import Path
import random
import re
import time
from typing import Callable, Iterable, Literal, Optional

import cv2
import numpy as np

from onmyoji.bot import Bot
from onmyoji.exceptions import TemplateNotExistedError
from onmyoji.logger import get_logger
from onmyoji.mapping import TEMPLATES
from onmyoji.ocr_engine import ocr
from onmyoji.tasks.battle_preset import apply_battle_preset, raise_if_preset_not_found
from onmyoji.tasks.bonus import BonusType
from onmyoji.types.scene import Scene, SceneElement
from onmyoji.types.template import Template
from onmyoji.types.types import Point, Size

logger = get_logger(__name__)

from onmyoji.tasks.exploration_parts.models import *
from onmyoji.tasks.exploration_parts.models import (_EXIT_CONFIRM_ZONE, _INT_PATTERN, _SETTLEMENT_ZONES, _WALK_LEFT_ZONE, _WALK_RIGHT_ZONE)  # noqa: F401

from onmyoji.tasks.exploration_parts.models import (
    _BUFF_SCALES,
    _EXIT_CONFIRM_ZONE,
    _SETTLEMENT_ZONES,
    _WALK_LEFT_ZONE,
    _WALK_RIGHT_ZONE,
)
from onmyoji.tasks.exploration_parts.vision import *
from onmyoji.tasks.exploration_parts.vision import (
    _CHEST_BAND_Y1,
    _CHEST_BAND_Y2,
)

class ExplorationRunner:
    """阴阳师探索副本全流程拟人自动化模块（含弱网等待与重试容错）。"""

    def __init__(
        self,
        bot: Bot,
        config: Optional[ExplorationConfig] = None,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
        time_fn: Callable[[], float] = time.monotonic,
        rng: Optional[random.Random] = None,
        monster_detector: Optional[
            Callable[[np.ndarray], list[MonsterCandidate]]
        ] = None,
        reward_ticket_detector: Optional[Callable[[np.ndarray], int]] = None,
        boss_detector: Optional[Callable[[np.ndarray], list[Point]]] = None,
        chest_detector: Optional[Callable[[np.ndarray], list[Point]]] = None,
        on_battle_prepare: Optional[Callable[[], None]] = None,
    ) -> None:
        self.bot = bot
        self.config = config or ExplorationConfig()
        self._sleep = sleep_fn
        self._now = time_fn
        self._rng = rng or random.Random()
        self._monster_detector = monster_detector
        self._reward_ticket_detector = reward_ticket_detector
        self._boss_detector = boss_detector
        self._chest_detector = chest_detector
        self._on_battle_prepare = on_battle_prepare
        self._battle_prepare_preset_applied: bool = False
        self._timing_profile_key = (
            f"explore:{self.config.difficulty}:{self.config.preset_team.strip() or 'default'}"
        )
        initial_dur = self.config.expected_battle_duration
        initial_locked = bool(self.config.battle_duration_locked)
        if (
            not initial_locked
            and self.config.timing_cache_path is not None
            and abs(initial_dur - ExplorationConfig.expected_battle_duration) < 1e-6
        ):
            cached = load_cached_battle_duration(
                self.config.timing_cache_path, self._timing_profile_key
            )
            if cached is not None:
                initial_dur = cached
                initial_locked = True
                logger.info(
                    "加载已校准的探索战斗时长: %.2fs（%s，已锁定免重复测量）",
                    initial_dur,
                    self._timing_profile_key,
                )
        self._battle_timer = AdaptiveBattleTimer(
            initial_duration=initial_dur,
            alpha=self.config.battle_duration_alpha,
            min_duration=self.config.min_expected_battle_duration,
            max_duration=self.config.max_expected_battle_duration,
            locked=initial_locked,
        )
        self._stamina_drop_streak: int = 0

    @property
    def expected_battle_duration(self) -> float:
        """当前自适应修正后的单场探索战斗预期耗时（秒）。"""
        return self._battle_timer.expected_duration

    def _human_pause(self, delay_range: tuple[float, float]) -> None:
        low, high = delay_range
        if high <= 0:
            return
        mean = (low + high) / 2.0
        sigma = max((high - low) / 6.0, 1e-6)
        delay = self._rng.gauss(mean, sigma)
        delay = max(low, min(high, delay))
        self._sleep(delay)

    def _supports_frame_reuse(self) -> bool:
        return isinstance(getattr(self.bot, "_bot", self.bot), Bot)

    def _exists_on_frame(
        self,
        element: SceneElement,
        screen: Optional[np.ndarray],
        *,
        text: Optional[str] = None,
        is_precise: bool = True,
    ) -> bool:
        if screen is not None and self._supports_frame_reuse():
            return self.bot.exists_scene_element(
                element, text=text, is_precise=is_precise, screen=screen
            )
        return self.bot.exists_scene_element(
            element, text=text, is_precise=is_precise
        )

    def _click_on_frame(
        self,
        element: SceneElement,
        screen: Optional[np.ndarray],
        *,
        text: Optional[str] = None,
        is_precise: bool = True,
    ) -> Point:
        if screen is not None and self._supports_frame_reuse():
            return self.bot.click_scene_element(
                element, text=text, is_precise=is_precise, screen=screen
            )
        return self.bot.click_scene_element(
            element, text=text, is_precise=is_precise
        )

    def _get_text_on_frame(
        self, element: SceneElement, screen: Optional[np.ndarray]
    ) -> Optional[str]:
        if screen is not None and self._supports_frame_reuse():
            return self.bot.get_current_text_on_scene_element(element, screen=screen)
        return self.bot.get_current_text_on_scene_element(element)

    def _wait_for_scenes_with_frame(
        self,
        expected: tuple[Scene, ...],
        timeout: Optional[float] = None,
    ) -> tuple[Scene, np.ndarray]:
        """在网络慢或过场加载（Scene.UNKNOWN）时持续轮询；若长时间滞留 UNKNOWN 则自动尝试退出恢复。"""
        limit = self.config.scene_wait_timeout if timeout is None else timeout
        deadline = self._now() + max(0.0, limit)
        unknown_since: Optional[float] = None
        recovered_unknown = False
        scene, screen = self.bot.detect_current_scene()
        while scene not in expected and self._now() < deadline:
            if scene == Scene.BATTLE_DEFEAT:
                unknown_since = None
                if hasattr(self.bot, "dismiss_battle_defeat"):
                    self.bot.dismiss_battle_defeat()
                else:
                    self._tap_settlement_area()
            elif scene != Scene.UNKNOWN:
                return scene, screen
            else:
                now = self._now()
                if unknown_since is None:
                    unknown_since = now
                if (
                    not recovered_unknown
                    and hasattr(self.bot, "recover_from_unknown_scene")
                    and (now - unknown_since) >= self.config.unknown_recovery_delay
                ):
                    logger.warning(
                        "探索任务持续滞留未知场景 %.1fs，尝试通过退出按钮/空白区自动恢复...",
                        now - unknown_since,
                    )
                    self.bot.recover_from_unknown_scene()
                    recovered_unknown = True
                    unknown_since = None
                else:
                    self._sleep(self.config.poll_interval)
            scene, screen = self.bot.detect_current_scene()
        return scene, screen

    def _wait_for_scenes(
        self,
        expected: tuple[Scene, ...],
        timeout: Optional[float] = None,
    ) -> Scene:
        scene, _ = self._wait_for_scenes_with_frame(expected, timeout=timeout)
        return scene

    def _refresh_resources(
        self,
        scene: Scene,
        stats: ExplorationStats,
        screen: Optional[np.ndarray] = None,
    ) -> None:
        """根据当前场景刷新体力与突破券读数（复用当前帧并跳过走廊内万级体力的冗余 OCR）。"""
        if self.config.check_stamina:
            skip_stage_ocr = (
                scene == Scene.EXPLORATION_STAGE
                and stats.last_stamina is not None
                and stats.last_stamina >= 10000
            )
            if not skip_stage_ocr:
                stamina_elem = (
                    SceneElement.OCR_EXPLORE_CHAPTER_STAMINA
                    if scene == Scene.EXPLORATION_CHAPTER
                    else SceneElement.OCR_STAMINA
                )
                text = self._get_text_on_frame(stamina_elem, screen)
                stamina = parse_stamina(text)
                if stamina is not None:
                    prev_stamina = stats.last_stamina
                    # 防止切图过场（如退出副本回到大地图）把高体力单帧误读为个位数；需连续 2 帧确认才接受骤降
                    if (
                        prev_stamina is not None
                        and prev_stamina >= 200
                        and stamina < 50
                        and self._stamina_drop_streak < 1
                    ):
                        self._stamina_drop_streak += 1
                        logger.warning(
                            "忽略单帧疑似体力 OCR 误读: %d -> %d (原始文本=%r, 场景=%s)",
                            prev_stamina,
                            stamina,
                            text,
                            scene.name,
                        )
                    else:
                        self._stamina_drop_streak = 0
                        if stats.initial_stamina is None:
                            stats.initial_stamina = stamina
                        stats.last_stamina = stamina
                        if stamina != prev_stamina:
                            logger.info(
                                "识别到体力: %d (原始文本=%r, 场景=%s)",
                                stamina,
                                text,
                                scene.name,
                            )
                elif scene == Scene.EXPLORATION_CHAPTER:
                    logger.warning("章节页未识别到体力 (原始文本=%r)", text)

        if scene == Scene.EXPLORATION_CHAPTER:
            ticket_text = self._get_text_on_frame(
                SceneElement.OCR_EXPLORE_REALM_TICKET, screen
            )
            tickets = parse_realm_tickets(ticket_text)
            if tickets is not None:
                stats.last_realm_tickets = tickets
        elif scene == Scene.EXPLORATION_MAP:
            ticket_text = self._get_text_on_frame(
                SceneElement.OCR_EXPLORE_MAP_REALM_TICKET, screen
            )
            tickets = parse_realm_tickets(ticket_text)
            if tickets is not None:
                stats.last_realm_tickets = tickets
            ct_text = self._get_text_on_frame(
                SceneElement.OCR_EXPLORE_CHALLENGE_TICKET, screen
            )
            if ct_text:
                ct_m = _INT_PATTERN.search(ct_text.replace(",", "").replace(" ", ""))
                if ct_m:
                    stats.last_challenge_tickets = int(ct_m.group(1))

    def _compute_stamina_consumed(self, stats: ExplorationStats) -> int:
        """计算已消耗体力（兼容 '4.1万' 粗粒度显示与精确数值显示）。"""
        by_battles = stats.battles_completed * max(0, self.config.stamina_per_battle)
        if (
            stats.initial_stamina is not None
            and stats.last_stamina is not None
            and stats.initial_stamina < 10000
            and stats.last_stamina < 10000
        ):
            by_ocr = max(0, stats.initial_stamina - stats.last_stamina)
            stats.stamina_consumed = max(by_battles, by_ocr)
        else:
            stats.stamina_consumed = by_battles
        return stats.stamina_consumed

    def _check_stop_conditions(
        self,
        scene: Scene,
        stats: ExplorationStats,
        screen: Optional[np.ndarray] = None,
    ) -> Optional[StopReason]:
        """统一检查所有停止条件，满足任一条件即返回对应 StopReason。"""
        self._refresh_resources(scene, stats, screen=screen)
        consumed = self._compute_stamina_consumed(stats)

        if (
            self.config.max_stamina_consume is not None
            and self.config.max_stamina_consume > 0
            and consumed >= self.config.max_stamina_consume
        ):
            return StopReason.STAMINA_CONSUMED_LIMIT

        if (
            self.config.check_stamina
            and self.config.min_stamina > 0
            and stats.last_stamina is not None
            and stats.last_stamina < self.config.min_stamina
        ):
            # 若之前记录过充足体力或在过渡场景读到低体力，快速复检一帧防止 OCR 瞬时误判
            if (
                scene == Scene.EXPLORATION_MAP
                or (
                    stats.initial_stamina is not None
                    and stats.initial_stamina >= max(200, self.config.min_stamina * 3)
                )
            ):
                if self.config.poll_interval > 0:
                    self._sleep(min(0.25, self.config.poll_interval * 2))
                recheck_scene, recheck_frame = self.bot.detect_current_scene()
                stamina_elem = (
                    SceneElement.OCR_EXPLORE_CHAPTER_STAMINA
                    if recheck_scene == Scene.EXPLORATION_CHAPTER
                    else SceneElement.OCR_STAMINA
                )
                recheck_val = parse_stamina(
                    self._get_text_on_frame(stamina_elem, recheck_frame)
                )
                if recheck_val is not None and recheck_val >= self.config.min_stamina:
                    stats.last_stamina = recheck_val
                    return None
            return StopReason.INSUFFICIENT_STAMINA

        if stats.last_realm_tickets is not None:
            curr_tickets, cap_tickets = stats.last_realm_tickets
            if (
                self.config.max_realm_tickets is not None
                and curr_tickets >= self.config.max_realm_tickets
            ):
                return StopReason.REALM_TICKETS_FULL
            if (
                self.config.stop_on_realm_tickets_full
                and cap_tickets > 0
                and curr_tickets >= cap_tickets
            ):
                return StopReason.REALM_TICKETS_FULL

        if (
            self.config.max_battles > 0
            and stats.battles_completed >= self.config.max_battles
        ):
            return StopReason.MAX_BATTLES_REACHED

        if (
            self.config.max_chapters > 0
            and stats.chapters_completed >= self.config.max_chapters
        ):
            return StopReason.MAX_CHAPTERS_REACHED

        return None

    def _detect_monsters_single_frame(self, screen: np.ndarray) -> list[MonsterCandidate]:
        if self._monster_detector is not None:
            return self._monster_detector(screen)
        return detect_monsters_with_buffs(
            screen,
            battle_icon_threshold=self.config.battle_icon_threshold,
            buff_threshold=self.config.buff_match_threshold,
        )

    def observe_monsters(
        self, initial_screen: Optional[np.ndarray] = None
    ) -> list[MonsterCandidate]:
        """多帧采样融合 3D 环绕 buff，避免单帧旋转遮挡导致漏检目标怪（首帧可复用）。"""
        frames = (
            max(1, self.config.buff_observe_frames)
            if self.config.target_buffs
            else 1
        )
        merged: list[tuple[Point, dict[MonsterBuff, float]]] = []

        for frame_idx in range(frames):
            screen = (
                initial_screen
                if frame_idx == 0 and initial_screen is not None
                else self.bot.capturer.capture()
            )
            detected = self._detect_monsters_single_frame(screen)
            if frame_idx == 0 and not detected:
                # 首帧视野内没有任何怪物时直接返回，无需继续多帧采样空走廊
                return []

            for monster in detected:
                matched_slot = None
                for idx, (pt, _) in enumerate(merged):
                    if (
                        abs(pt.x - monster.battle_icon_center.x) <= 70
                        and abs(pt.y - monster.battle_icon_center.y) <= 70
                    ):
                        matched_slot = idx
                        break

                if matched_slot is None:
                    scores = dict(monster.buff_scores)
                    for buff in monster.buffs:
                        scores[buff] = max(
                            scores.get(buff, 0.0), self.config.buff_match_threshold
                        )
                    merged.append((monster.battle_icon_center, scores))
                else:
                    _, old_scores = merged[matched_slot]
                    for buff, score in monster.buff_scores.items():
                        if score > old_scores.get(buff, 0.0):
                            old_scores[buff] = score
                    for buff in monster.buffs:
                        old_scores[buff] = max(
                            old_scores.get(buff, 0.0), self.config.buff_match_threshold
                        )
                    # 使用最新一帧的实时坐标，避免怪物走动后点击到旧坐标
                    merged[matched_slot] = (monster.battle_icon_center, old_scores)

            candidates = self._build_candidates(merged)
            if not self.config.target_buffs:
                return candidates
            if any(
                m.matches(self.config.target_buffs, self.config.buff_match_mode)
                for m in candidates
            ):
                return candidates
            if frame_idx + 1 < frames and self.config.buff_observe_interval > 0:
                self._sleep(self.config.buff_observe_interval)

        return self._build_candidates(merged)

    def _build_candidates(
        self, merged: list[tuple[Point, dict[MonsterBuff, float]]]
    ) -> list[MonsterCandidate]:
        result: list[MonsterCandidate] = []
        for center, scores in merged:
            top_buffs = [
                buff
                for buff, sc in sorted(
                    scores.items(), key=lambda kv: kv[1], reverse=True
                )
                if sc >= self.config.buff_match_threshold
            ][:2]
            result.append(
                MonsterCandidate(
                    battle_icon_center=center,
                    buffs=frozenset(top_buffs),
                    buff_scores=scores,
                )
            )
        return result

    def _click_monster(self, monster: MonsterCandidate) -> None:
        """拟人点击目标怪物的双剑图标。"""
        tmpl = TEMPLATES[SceneElement.ICON_EXPLORE_BATTLE]
        area = (
            Size(*tmpl.image.shape[0:2])
            if isinstance(tmpl, Template) and tmpl.path.exists()
            else Size(74, 74)
        )
        self.bot.controller.click(monster.battle_icon_center, area)
        self._human_pause(self.config.action_delay_range)

    def _relocate_monster(
        self, previous: MonsterCandidate
    ) -> Optional[MonsterCandidate]:
        """怪物在走廊中会实时走动，重试前重新截屏定位最近的合法怪物坐标。"""
        screen = self.bot.capturer.capture()
        detected = self._detect_monsters_single_frame(screen)
        if not detected:
            return None
        matching = [
            m
            for m in detected
            if m.matches(self.config.target_buffs, self.config.buff_match_mode)
        ]
        pool = matching or detected
        return min(
            pool,
            key=lambda m: abs(
                m.battle_icon_center.x - previous.battle_icon_center.x
            )
            + abs(m.battle_icon_center.y - previous.battle_icon_center.y),
        )

    def _engage_monster(self, monster: MonsterCandidate) -> bool:
        """点击怪物并确认已离开走廊进入战斗加载；若怪物走动导致点空则快速重新定位补点。"""
        current = monster
        attempts = max(1, self.config.action_retries)
        per_try_wait = min(self.config.battle_enter_timeout, 2.0)

        for attempt in range(attempts):
            buff_names = [
                b.value for b in sorted(current.buffs, key=lambda x: x.value)
            ]
            logger.info(
                "点击探索怪物 (%d, %d)，识别 buff=%s",
                int(current.battle_icon_center.x),
                int(current.battle_icon_center.y),
                buff_names or "无",
            )
            self._click_monster(current)
            deadline = self._now() + max(0.0, per_try_wait)
            while True:
                scene, _ = self.bot.detect_current_scene()
                if scene != Scene.EXPLORATION_STAGE:
                    return True
                if self._now() >= deadline:
                    break
                self._sleep(self.config.poll_interval)

            if attempt + 1 < attempts:
                logger.warning(
                    "点击怪物后未进入战斗，重新定位怪物坐标重试 (%d/%d)",
                    attempt + 1,
                    attempts,
                )
                if self.config.retry_delay > 0:
                    self._sleep(min(self.config.retry_delay, 0.3))
                relocated = self._relocate_monster(current)
                if relocated is not None:
                    current = relocated
                else:
                    return False

        logger.warning("多次点击怪物仍未进入战斗，跳过本次目标")
        return False

    def enter_chapter(self) -> bool:
        """在章节详情页选择难度并点击探索按钮进入副本（支持弱网延迟重试）。"""
        diff_element = (
            SceneElement.OCR_EXPLORE_HARD
            if self.config.difficulty == "困难"
            else SceneElement.OCR_EXPLORE_NORMAL
        )
        attempts = max(1, self.config.action_retries)

        for attempt in range(attempts):
            scene, _ = self.bot.detect_current_scene()
            if scene == Scene.EXPLORATION_STAGE:
                return True

            diff_tmpl = TEMPLATES.get(diff_element)
            if diff_tmpl is not None and hasattr(diff_tmpl, "roi"):
                p1, p2 = diff_tmpl.roi
                diff_center = Point((p1.x + p2.x) // 2, (p1.y + p2.y) // 2)
                diff_size = Size(max(10, p2.y - p1.y), max(10, p2.x - p1.x))
                self.bot.controller.click(diff_center, diff_size)
                self._human_pause(self.config.action_delay_range)

            try:
                self.bot.click_scene_element(SceneElement.BTN_EXPLORE_ENTER)
            except TemplateNotExistedError:
                if attempt + 1 < attempts and self.config.retry_delay > 0:
                    self._sleep(self.config.retry_delay)
                continue

            try:
                self.bot.wait_for_scene(
                    Scene.EXPLORATION_STAGE,
                    timeout=self.config.enter_timeout,
                    interval=self.config.poll_interval,
                )
                logger.info("已进入探索副本（难度: %s）", self.config.difficulty)
                return True
            except TimeoutError:
                if attempt + 1 < attempts:
                    logger.warning(
                        "等待进入探索副本超时，重试 (%d/%d)",
                        attempt + 1,
                        attempts,
                    )
                    if self.config.retry_delay > 0:
                        self._sleep(self.config.retry_delay)

        logger.error("多次尝试进入探索章节失败")
        return False

    def exit_stage(self) -> Scene:
        """从探索走廊主动退出，返回章节页或探索大地图（含弹窗等待与重试）。"""
        attempts = max(1, self.config.action_retries)
        scene = Scene.EXPLORATION_STAGE

        for attempt in range(attempts):
            # 若退出确认弹窗已打开，直接点击「确认」而不再重复点返回
            if not self.bot.exists_scene_element(SceneElement.BTN_EXPLORE_EXIT_CONFIRM):
                try:
                    self.bot.click_scene_element(SceneElement.BTN_RETURN)
                    self._human_pause(self.config.action_delay_range)
                except TemplateNotExistedError:
                    pass

                scene, _ = self.bot.detect_current_scene()
                if scene in (Scene.EXPLORATION_CHAPTER, Scene.EXPLORATION_MAP):
                    return scene

                # 快速轮询等待退出确认弹窗弹出，避免死等
                popup_deadline = self._now() + min(max(self.config.retry_delay, 0.0), 0.8)
                poll_step = self.config.poll_interval if self.config.poll_interval > 0 else 0.15
                while self._now() < popup_deadline:
                    if self.bot.exists_scene_element(SceneElement.BTN_EXPLORE_EXIT_CONFIRM):
                        self._human_pause(self.config.action_delay_range)
                        break
                    self._sleep(min(poll_step, max(0.0, popup_deadline - self._now())))

            try:
                self.bot.click_scene_element(SceneElement.BTN_EXPLORE_EXIT_CONFIRM)
                logger.info("点击退出探索弹窗「确认」按钮")
            except TemplateNotExistedError:
                confirm_center, confirm_area = _EXIT_CONFIRM_ZONE
                self.bot.controller.click(confirm_center, confirm_area)
            self._human_pause(self.config.action_delay_range)

            deadline = self._now() + self.config.enter_timeout
            while True:
                scene, _ = self.bot.detect_current_scene()
                if scene in (Scene.EXPLORATION_CHAPTER, Scene.EXPLORATION_MAP):
                    return scene
                if self._now() >= deadline:
                    break
                self._sleep(self.config.poll_interval)

            if attempt + 1 < attempts and self.config.retry_delay > 0:
                self._sleep(self.config.retry_delay)

        return scene

    def _reopen_chapter_from_map(self) -> bool:
        """当退回到探索大地图时，若配置了章节入口坐标则自动重试重新打开章节弹窗（含误点未知场景自动退回）。"""
        if self.config.chapter_entry_point is None:
            return False
        attempts = max(1, self.config.action_retries)
        per_attempt_timeout = min(self.config.enter_timeout, 5.0)
        for attempt in range(attempts):
            scene, _ = self.bot.detect_current_scene()
            if scene == Scene.EXPLORATION_CHAPTER:
                return True
            if scene == Scene.UNKNOWN and hasattr(self.bot, "recover_from_unknown_scene"):
                scene = self.bot.recover_from_unknown_scene()
                if scene == Scene.EXPLORATION_CHAPTER:
                    return True
            if scene != Scene.EXPLORATION_MAP and hasattr(self.bot, "navigate_to"):
                try:
                    self.bot.navigate_to(Scene.EXPLORATION_MAP)
                except Exception:
                    pass

            # 收窄高度至 40px（y ±20px），避免贴边误触第28章卡片下方的秘闻/百战入口
            self.bot.controller.click(self.config.chapter_entry_point, Size(40, 120))
            self._human_pause(self.config.action_delay_range)
            deadline = self._now() + max(0.5, per_attempt_timeout)
            unknown_since: Optional[float] = None
            while self._now() < deadline:
                cur_scene, _ = self.bot.detect_current_scene()
                if cur_scene == Scene.EXPLORATION_CHAPTER:
                    return True
                if cur_scene == Scene.UNKNOWN:
                    if unknown_since is None:
                        unknown_since = self._now()
                    elif (
                        (self._now() - unknown_since) >= 2.0
                        and hasattr(self.bot, "recover_from_unknown_scene")
                    ):
                        logger.warning("点击探索章节入口后误入未知界面，自动退出并重试")
                        self.bot.recover_from_unknown_scene()
                        break
                else:
                    unknown_since = None
                self._sleep(self.config.poll_interval)
            if attempt + 1 < attempts and self.config.retry_delay > 0:
                self._sleep(self.config.retry_delay)
        return False

    def _walk_one_step(self, direction: Literal["right", "left"]) -> None:
        """通过点击走廊左右安全地面实现拟人走动（不依赖滑动接口）。"""
        center, area = _WALK_RIGHT_ZONE if direction == "right" else _WALK_LEFT_ZONE
        self.bot.controller.click(center, area)
        self._human_pause(self.config.walk_delay_range)

    def _tap_settlement_area(self) -> None:
        """随机选择自然落点区点击，完成胜利结算与达摩开奖。"""
        center, area = self._rng.choice(_SETTLEMENT_ZONES)
        self.bot.controller.click(center, area)
        self._human_pause(self.config.settle_delay_range)

    def _detect_reward_realm_tickets(self, screen: np.ndarray) -> int:
        if self._reward_ticket_detector is not None:
            return max(0, int(self._reward_ticket_detector(screen)))
        return detect_reward_realm_tickets(screen)

    def _record_reward_realm_tickets(
        self, screen: np.ndarray, stats: ExplorationStats
    ) -> int:
        dropped = self._detect_reward_realm_tickets(screen)
        if dropped <= 0:
            return 0
        stats.realm_tickets_gained += dropped
        if stats.last_realm_tickets is not None:
            curr, cap = stats.last_realm_tickets
            new_curr = min(cap, curr + dropped) if cap > 0 else curr + dropped
            stats.last_realm_tickets = (new_curr, cap)
            ticket_desc = f"{new_curr}/{cap}"
        else:
            ticket_desc = f"本轮累计+{stats.realm_tickets_gained}"
        logger.info("战斗胜利奖励掉落突破券 +%d（当前突破券: %s）", dropped, ticket_desc)
        return dropped

    @staticmethod
    def _extract_auto_roi(screen: Optional[np.ndarray]) -> Optional[np.ndarray]:
        if screen is None or screen.ndim < 2:
            return None
        tmpl = TEMPLATES.get(SceneElement.OCR_BATTLE_AUTO)
        if tmpl is None or not hasattr(tmpl, "roi"):
            return None
        p1, p2 = tmpl.roi
        h, w = screen.shape[:2]
        if p2.y > h or p2.x > w or p2.y <= p1.y or p2.x <= p1.x:
            return None
        return screen[p1.y : p2.y, p1.x : p2.x]

    def _finish_battle_timing(
        self,
        *,
        start: float,
        combat_end_elapsed: Optional[float],
        settlement_taps: int,
        settlement_start_elapsed: Optional[float] = None,
        stats: Optional[ExplorationStats] = None,
    ) -> None:
        was_locked = self._battle_timer.is_locked
        prev = self._battle_timer.expected_duration
        total = max(0.0, self._now() - start)
        updated = self._battle_timer.record(
            total_duration=total,
            combat_end_elapsed=combat_end_elapsed,
            settlement_taps=settlement_taps,
            settlement_start_elapsed=settlement_start_elapsed,
        )
        now_locked = self._battle_timer.is_locked
        if stats is not None:
            stats.final_expected_battle_duration = updated
            stats.battle_duration_locked = now_locked
        if now_locked and not was_locked:
            if self.config.timing_cache_path is not None:
                save_cached_battle_duration(
                    self.config.timing_cache_path, self._timing_profile_key, updated
                )
            logger.info(
                "探索战斗完成：总耗时 %.2fs（结算点击 %d 次），战斗时长已校准锁定 %.2fs（后续战斗免测量直睡）",
                total,
                settlement_taps,
                updated,
            )
        elif was_locked and now_locked:
            logger.info(
                "探索战斗完成：总耗时 %.2fs（结算点击 %d 次，锁定预期 %.2fs）",
                total,
                settlement_taps,
                updated,
            )
        else:
            logger.info(
                "探索战斗完成：总耗时 %.2fs（结算点击 %d 次），预期战斗时长 %.2fs -> %.2fs",
                total,
                settlement_taps,
                prev,
                updated,
            )

    def _handle_battle(self, stats: Optional[ExplorationStats] = None) -> Scene:
        """接管完整战斗周期：已锁定时长时直睡跳过中段截屏/OCR，否则校准并自适应结算。"""
        start = self._now()
        battle_started = False
        auto_confirmed = False
        auto_roi_ref: Optional[np.ndarray] = None
        manual_streak = 0
        auto_toggle_attempts = 0
        reward_tickets_counted = False
        in_settlement = False
        combat_end_elapsed: Optional[float] = None
        settlement_start_elapsed: Optional[float] = None
        settlement_taps = 0
        idle_ticks = 0
        min_idle = max(1, self.config.settlement_idle_ticks)
        base_threshold = min(
            self.config.battle_enter_timeout,
            self._battle_timer.expected_duration,
        )
        # 锁定态加入拟人化开点时刻抖动（[-0.35s, +0.45s]），避免每场战斗在同一毫秒开始点结算
        if self._battle_timer.is_locked and self.config.settle_delay_range[1] > 0:
            tap_jitter = self._rng.uniform(-0.35, 0.45)
            adaptive_threshold = max(
                0.5,
                min(self.config.battle_enter_timeout, base_threshold + tap_jitter),
            )
            wake_margin = self._rng.uniform(0.85, 1.35)
        else:
            adaptive_threshold = base_threshold
            wake_margin = 1.0

        # 阵容战斗时长已校准锁定且已固定阵容：直接分片静默等待至临近结束，全程零截屏/零 OCR 开销
        if self._battle_timer.is_locked and self.config.ensure_team_locked:
            fast_wait = max(0.0, adaptive_threshold - wake_margin)
            while fast_wait > 0.0 and (self._now() - start) < fast_wait:
                rem = fast_wait - (self._now() - start)
                self._sleep(min(0.4, rem))

        while self._now() - start < self.config.battle_timeout:
            scene, screen = self.bot.detect_current_scene()
            if scene in (
                Scene.EXPLORATION_STAGE,
                Scene.EXPLORATION_CHAPTER,
                Scene.EXPLORATION_MAP,
            ):
                self._finish_battle_timing(
                    start=start,
                    combat_end_elapsed=combat_end_elapsed,
                    settlement_taps=settlement_taps,
                    settlement_start_elapsed=settlement_start_elapsed,
                    stats=stats,
                )
                self._human_pause(self.config.action_delay_range)
                return scene

            if scene == Scene.BATTLE_DEFEAT:
                if self._exists_on_frame(SceneElement.BTN_BATTLE_RETRY_CANCEL, screen):
                    logger.info("检测到战斗失败「是否再次挑战？」弹窗，点击「取消」")
                    self._human_pause(self.config.action_delay_range)
                    try:
                        self._click_on_frame(SceneElement.BTN_BATTLE_RETRY_CANCEL, screen)
                    except TemplateNotExistedError:
                        pass
                else:
                    self._tap_settlement_area()
                    settlement_taps += 1
                continue

            if in_settlement:
                if self._exists_on_frame(SceneElement.BTN_BATTLE_RETRY_CANCEL, screen):
                    logger.info("检测到战斗失败「是否再次挑战？」弹窗，点击「取消」")
                    self._human_pause(self.config.action_delay_range)
                    try:
                        self._click_on_frame(SceneElement.BTN_BATTLE_RETRY_CANCEL, screen)
                    except TemplateNotExistedError:
                        pass
                    self._sleep(self.config.poll_interval)
                    continue

                # 结算连点多次仍未退出且画面出现明确退出按钮（× / 左上角倒三角），说明误入未知界面
                if (
                    scene == Scene.UNKNOWN
                    and settlement_taps >= 6
                    and settlement_taps % 2 == 0
                    and isinstance(screen, np.ndarray)
                    and screen.size > 0
                    and hasattr(self.bot, "_find_unknown_exit_button")
                    and hasattr(self.bot, "recover_from_unknown_scene")
                    and self.bot._find_unknown_exit_button(screen) is not None
                ):
                    logger.warning("探索结算期间检测到未知界面退出按钮，自动退出恢复")
                    return self.bot.recover_from_unknown_scene()

                if (
                    not reward_tickets_counted
                    and stats is not None
                    and isinstance(screen, np.ndarray)
                    and screen.size > 0
                ):
                    if self._record_reward_realm_tickets(screen, stats) > 0:
                        reward_tickets_counted = True

                self._tap_settlement_area()
                settlement_taps += 1
                continue

            if self._exists_on_frame(SceneElement.BTN_BATTLE_PREPARE, screen):
                self._prepare_before_ready()
                logger.info("检测到战斗准备界面，点击「准备」")
                self._human_pause(self.config.action_delay_range)
                try:
                    self._click_on_frame(SceneElement.BTN_BATTLE_PREPARE, screen)
                except TemplateNotExistedError:
                    pass
                battle_started = True
                idle_ticks = 0
                self._sleep(self.config.poll_interval)
                continue

            if not battle_started and self._exists_on_frame(
                SceneElement.OCR_BATTLE_PREPARE, screen, text="准备", is_precise=False
            ):
                self._prepare_before_ready()
                self._human_pause(self.config.action_delay_range)
                try:
                    self._click_on_frame(
                        SceneElement.OCR_BATTLE_PREPARE,
                        screen,
                        text="准备",
                        is_precise=False,
                    )
                except TemplateNotExistedError:
                    pass
                battle_started = True
                idle_ticks = 0
                self._sleep(self.config.poll_interval)
                continue

            cur_auto_roi = (
                self._extract_auto_roi(screen) if self._supports_frame_reuse() else None
            )
            if (
                auto_confirmed
                and auto_roi_ref is not None
                and cur_auto_roi is not None
                and cur_auto_roi.shape == auto_roi_ref.shape
                and float(
                    np.mean(
                        np.abs(
                            cur_auto_roi.astype(np.int16)
                            - auto_roi_ref.astype(np.int16)
                        )
                    )
                )
                < 14.0
            ):
                idle_ticks = 0
                remaining = adaptive_threshold - (self._now() - start)
                wait_step = (
                    max(self.config.poll_interval, 0.25)
                    if remaining > 1.5
                    else min(self.config.poll_interval, 0.08)
                )
                self._sleep(wait_step)
                continue

            auto_text = self._get_text_on_frame(SceneElement.OCR_BATTLE_AUTO, screen)
            if auto_text:
                if "自动" in auto_text:
                    battle_started = True
                    auto_confirmed = True
                    manual_streak = 0
                    if cur_auto_roi is not None and float(cur_auto_roi.std()) >= 1.0:
                        auto_roi_ref = cur_auto_roi.copy()
                    idle_ticks = 0
                    self._sleep(self.config.poll_interval)
                    continue
                if "手动" in auto_text:
                    battle_started = True
                    auto_confirmed = False
                    auto_roi_ref = None
                    idle_ticks = 0
                    manual_streak += 1
                    if (
                        self.config.ensure_auto_battle
                        and manual_streak >= 2
                        and auto_toggle_attempts < 3
                    ):
                        self._human_pause(self.config.action_delay_range)
                        try:
                            # 停顿后基于最新实时画面复核并点击，避免开战瞬态「手动」已自动切为「自动」后用旧帧误点切回「手动」
                            self.bot.click_scene_element(
                                SceneElement.OCR_BATTLE_AUTO,
                                text="手动",
                                is_precise=False,
                            )
                            auto_toggle_attempts += 1
                            manual_streak = 0
                            logger.info(
                                "探索战斗处于「手动」模式，已点击切换为「自动」(%d/3)",
                                auto_toggle_attempts,
                            )
                        except TemplateNotExistedError:
                            manual_streak = 0
                    self._sleep(self.config.poll_interval)
                    continue
            else:
                auto_roi_ref = None
                manual_streak = 0
                if battle_started and combat_end_elapsed is None:
                    combat_end_elapsed = self._now() - start

            # 若战斗失败界面误弹出「是否再次挑战？」确认框，先点「取消」关闭弹窗再退出
            if self._exists_on_frame(SceneElement.BTN_BATTLE_RETRY_CANCEL, screen):
                logger.info("检测到战斗失败「是否再次挑战？」弹窗，点击「取消」")
                self._human_pause(self.config.action_delay_range)
                try:
                    self._click_on_frame(SceneElement.BTN_BATTLE_RETRY_CANCEL, screen)
                except TemplateNotExistedError:
                    pass
                self._sleep(self.config.poll_interval)
                continue

            if (
                not reward_tickets_counted
                and stats is not None
                and isinstance(screen, np.ndarray)
                and screen.size > 0
            ):
                if self._record_reward_realm_tickets(screen, stats) > 0:
                    reward_tickets_counted = True

            idle_ticks += 1
            elapsed = self._now() - start
            # 长时间未检测到战斗界面且出现明确退出按钮（× / 倒三角），直接脱离未知界面
            if (
                scene == Scene.UNKNOWN
                and not battle_started
                and elapsed >= min(self.config.battle_enter_timeout, 8.0)
                and isinstance(screen, np.ndarray)
                and screen.size > 0
                and hasattr(self.bot, "_find_unknown_exit_button")
                and hasattr(self.bot, "recover_from_unknown_scene")
                and self.bot._find_unknown_exit_button(screen) is not None
            ):
                logger.warning("探索战斗等待期间检测到未知界面退出按钮，自动退出恢复")
                return self.bot.recover_from_unknown_scene()
            reached_expected = elapsed >= adaptive_threshold
            # 达到预期战斗时长后 1 帧即可切入快速结算，未达预期时仍按 min_idle 防误触
            required_idle = 1 if reached_expected else min_idle
            if (battle_started and idle_ticks >= required_idle) or (
                not battle_started and reached_expected and idle_ticks >= required_idle
            ):
                in_settlement = True
                if settlement_start_elapsed is None:
                    settlement_start_elapsed = elapsed
                self._tap_settlement_area()
                settlement_taps += 1
            else:
                self._sleep(self.config.poll_interval)

        raise TimeoutError(
            "Battle exceeded battle_timeout without returning to exploration."
        )

    def _next_sweep_steps(self) -> int:
        base = max(1, self.config.steps_per_sweep)
        if base <= 1:
            return 1
        return max(1, base + self._rng.choice((-1, 0, 1)))

    def _detect_bosses(self, screen: np.ndarray) -> list[Point]:
        if self._boss_detector is not None:
            return self._boss_detector(screen)
        return find_all_boss_icons(
            screen,
            threshold=self.config.boss_icon_threshold,
        )

    def _detect_chests(self, screen: np.ndarray) -> list[Point]:
        if self._chest_detector is not None:
            return self._chest_detector(screen)
        return find_all_chest_icons(
            screen,
            threshold=self.config.chest_icon_threshold,
        )

    def _engage_boss(self, boss_center: Point) -> bool:
        """点击探索 BOSS 专属战斗图标并确认进入战斗（若 BOSS 走动则快速重新定位补点）。"""
        current = boss_center
        attempts = max(1, self.config.action_retries)
        per_try_wait = min(self.config.battle_enter_timeout, 2.0)
        tmpl = TEMPLATES.get(SceneElement.ICON_EXPLORE_BOSS)
        area = (
            Size(*tmpl.image.shape[0:2])
            if isinstance(tmpl, Template) and tmpl.path.exists()
            else Size(84, 84)
        )

        for attempt in range(attempts):
            logger.info("点击探索 BOSS (%d, %d)", int(current.x), int(current.y))
            self.bot.controller.click(current, area)
            self._human_pause(self.config.action_delay_range)
            deadline = self._now() + max(0.0, per_try_wait)
            while True:
                scene, _ = self.bot.detect_current_scene()
                if scene != Scene.EXPLORATION_STAGE:
                    return True
                if self._now() >= deadline:
                    break
                self._sleep(self.config.poll_interval)

            if attempt + 1 < attempts:
                logger.warning(
                    "点击 BOSS 后未进入战斗，重新定位重试 (%d/%d)",
                    attempt + 1,
                    attempts,
                )
                if self.config.retry_delay > 0:
                    self._sleep(min(self.config.retry_delay, 0.25))
                re_scene, screen = self.bot.detect_current_scene()
                if re_scene != Scene.EXPLORATION_STAGE:
                    return True
                bosses = self._detect_bosses(screen)
                if not bosses:
                    return False
                current = min(
                    bosses,
                    key=lambda pt: abs(pt.x - current.x) + abs(pt.y - current.y),
                )

        logger.warning("多次点击 BOSS 仍未进入战斗，跳过本次目标")
        return False

    def _collect_boss_chests(self) -> Scene:
        """击败 BOSS 后点击场景中的宝箱并领取奖励，等待自动退出探索副本。"""
        tmpl = TEMPLATES.get(SceneElement.ICON_EXPLORE_CHEST)
        area = (
            Size(*tmpl.image.shape[0:2])
            if isinstance(tmpl, Template) and tmpl.path.exists()
            else Size(60, 60)
        )
        max_rounds = max(8, self.config.action_retries * 3)
        empty_ticks = 0
        scene = Scene.EXPLORATION_STAGE

        for _ in range(max_rounds):
            scene, screen = self.bot.detect_current_scene()
            if scene in (Scene.EXPLORATION_MAP, Scene.EXPLORATION_CHAPTER):
                logger.info("宝箱奖励已领取完毕，自动退出探索副本")
                return scene

            if scene == Scene.UNKNOWN:
                # 宝箱奖励弹窗或过场动画：点击结算区域领奖/继续
                self._tap_settlement_area()
                empty_ticks = 0
                continue

            if scene == Scene.EXPLORATION_STAGE:
                chests = self._detect_chests(screen)
                if chests:
                    target = chests[0]
                    logger.info(
                        "检测到 BOSS 宝箱 (%d, %d)，点击领取奖励",
                        int(target.x),
                        int(target.y),
                    )
                    self.bot.controller.click(target, area)
                    self._human_pause(self.config.action_delay_range)
                    empty_ticks = 0
                    continue
                empty_ticks += 1
                if empty_ticks >= 3:
                    break
                self._sleep(self.config.poll_interval)
                continue

            break

        return scene

    def _hunt_and_fight_boss(
        self, stats: ExplorationStats, direction: Literal["right", "left"]
    ) -> Optional[tuple[Optional[StopReason], Scene]]:
        """在清空普通目标怪后寻觅并击杀 BOSS，随后点击宝箱自动退出探索。"""
        sweep_steps = max(1, self.config.steps_per_sweep)
        max_boss_steps = sweep_steps * 2
        cur_dir = direction
        steps_in_dir = 0

        for step in range(max_boss_steps + 1):
            scene, screen = self.bot.detect_current_scene()
            if scene in (Scene.EXPLORATION_MAP, Scene.EXPLORATION_CHAPTER):
                stats.chapters_completed += 1
                return None, scene
            if scene != Scene.EXPLORATION_STAGE:
                return None

            # 若场景中已有宝箱，优先点击领奖并自动退出
            if self._detect_chests(screen):
                end_scene = self._collect_boss_chests()
                if end_scene in (Scene.EXPLORATION_MAP, Scene.EXPLORATION_CHAPTER):
                    stats.chapters_completed += 1
                    return None, end_scene
                return None

            bosses = self._detect_bosses(screen)
            if bosses:
                if not self._engage_boss(bosses[0]):
                    return None
                end_scene = self._handle_battle(stats)
                stats.battles_completed += 1
                self._compute_stamina_consumed(stats)
                if end_scene == Scene.EXPLORATION_STAGE:
                    end_scene = self._collect_boss_chests()
                if end_scene in (Scene.EXPLORATION_MAP, Scene.EXPLORATION_CHAPTER):
                    stats.chapters_completed += 1
                    return None, end_scene
                return None

            if step < max_boss_steps:
                self._walk_one_step(cur_dir)
                stats.walk_steps += 1
                steps_in_dir += 1
                if steps_in_dir >= sweep_steps:
                    cur_dir = "left" if cur_dir == "right" else "right"
                    steps_in_dir = 0

        return None

    def _ensure_team_locked(self, screen: np.ndarray) -> np.ndarray:
        """在探索副本内检查是否已开启固定阵容，若锁处于解锁态则先点击锁定再继续。"""
        if not self.config.ensure_team_locked:
            return screen
        current = screen
        attempts = min(3, max(1, self.config.action_retries))
        for attempt in range(attempts):
            if not self._exists_on_frame(
                SceneElement.ICON_EXPLORE_TEAM_UNLOCKED, current
            ):
                if attempt > 0:
                    logger.info("探索副本已开启固定阵容")
                return current
            logger.info(
                "探索副本检测到未固定阵容，点击开启固定阵容 (%d/%d)",
                attempt + 1,
                attempts,
            )
            try:
                self._click_on_frame(
                    SceneElement.ICON_EXPLORE_TEAM_UNLOCKED, current
                )
            except TemplateNotExistedError:
                return current
            self._human_pause(self.config.action_delay_range)
            if self.config.poll_interval > 0:
                self._sleep(min(self.config.poll_interval, 0.35))
            _, current = self.bot.detect_current_scene()
        if not self._exists_on_frame(
            SceneElement.ICON_EXPLORE_TEAM_UNLOCKED, current
        ):
            logger.info("探索副本已开启固定阵容")
        else:
            logger.warning("多次点击探索固定阵容锁图标后仍显示未固定，继续执行")
        return current

    def _prepare_before_ready(self) -> None:
        """在未固定阵容进入战斗准备界面时，统一通过准备界面预设（阵容+御魂）与加成钩子。"""
        spec = self.config.preset_team.strip()
        if spec and not getattr(self, "_battle_prepare_preset_applied", False):
            preset_res = apply_battle_preset(
                self.bot,
                Scene.BATTLE_PREPARE,
                spec,
                action_retries=self.config.action_retries,
                sleep_fn=self._sleep,
                time_fn=self._now,
            )
            raise_if_preset_not_found(preset_res, spec)
            self._battle_prepare_preset_applied = True
            self._preset_team_applied = True
        if self._on_battle_prepare is not None:
            self._on_battle_prepare()

    def _apply_preset_team_if_configured(self, screen: np.ndarray) -> np.ndarray:
        """若配置了 preset_team 且启用了固定阵容，则在探索走廊内通过「队伍预设」弹窗切换御魂。"""
        spec = self.config.preset_team.strip()
        if not spec or not self.config.ensure_team_locked:
            return screen
        import sys
        _facade = sys.modules.get("onmyoji.tasks.exploration")
        _apply_fn = getattr(_facade, "apply_battle_preset", apply_battle_preset)
        preset_res = _apply_fn(
            self.bot,
            Scene.EXPLORATION_STAGE,
            spec,
            action_retries=self.config.action_retries,
            sleep_fn=self._sleep,
            time_fn=self._now,
        )
        raise_if_preset_not_found(preset_res, spec)
        _, current = self.bot.detect_current_scene()
        return current

    def _run_stage_loop(
        self, stats: ExplorationStats
    ) -> tuple[Optional[StopReason], Scene]:
        """在单轮探索副本走廊内寻怪、按 buff 过滤并巡逻（普通怪清完后再打 BOSS 并开宝箱）。"""
        direction: Literal["right", "left"] = "right"
        steps_in_current_dir = 0
        empty_sweeps = 0
        target_steps = self._next_sweep_steps()
        team_lock_checked = False

        while True:
            scene, screen = self._wait_for_scenes_with_frame(
                (
                    Scene.EXPLORATION_STAGE,
                    Scene.EXPLORATION_CHAPTER,
                    Scene.EXPLORATION_MAP,
                )
            )
            if scene in (Scene.EXPLORATION_MAP, Scene.EXPLORATION_CHAPTER):
                stats.chapters_completed += 1
                return None, scene

            stop_reason = self._check_stop_conditions(scene, stats, screen=screen)
            if stop_reason is not None:
                return stop_reason, scene

            if scene != Scene.EXPLORATION_STAGE:
                if (
                    hasattr(self.bot, "navigate_to")
                    and getattr(self, "_task_recovery_count", 0) < 3
                ):
                    self._task_recovery_count = getattr(self, "_task_recovery_count", 0) + 1
                    logger.warning(
                        "探索副本中意外落入 %s，尝试自动导航回探索大地图并续刷 (%d/3)",
                        scene.name,
                        self._task_recovery_count,
                    )
                    try:
                        self.bot.navigate_to(Scene.EXPLORATION_MAP)
                        return None, Scene.EXPLORATION_MAP
                    except Exception:
                        pass
                stats.detail = f"unexpected_scene:{scene.name}"
                return StopReason.UNSUPPORTED_SCENE, scene

            if not team_lock_checked:
                if not getattr(self, "_preset_team_applied", False):
                    screen = self._apply_preset_team_if_configured(screen)
                    self._preset_team_applied = True
                screen = self._ensure_team_locked(screen)
                team_lock_checked = True

            # 若当前走廊已出现打完 BOSS 的宝箱，直接复用当前帧检测并领取退出
            if self._detect_chests(screen):
                end_scene = self._collect_boss_chests()
                if end_scene in (Scene.EXPLORATION_MAP, Scene.EXPLORATION_CHAPTER):
                    stats.chapters_completed += 1
                    return None, end_scene
                continue

            monsters = self.observe_monsters(initial_screen=screen)
            matching = [
                m
                for m in monsters
                if m.matches(self.config.target_buffs, self.config.buff_match_mode)
            ]
            if matching:
                target = max(
                    matching,
                    key=lambda m: (
                        len(m.buffs & frozenset(self.config.target_buffs or ())),
                        sum(m.buff_scores.values()),
                    ),
                )
                if not self._engage_monster(target):
                    # 弱网下重试多次仍未进入战斗，跳过本次重新巡检，不误计战斗次数
                    continue
                end_scene = self._handle_battle(stats)
                stats.battles_completed += 1
                self._compute_stamina_consumed(stats)
                empty_sweeps = 0
                steps_in_current_dir = 0
                if end_scene in (Scene.EXPLORATION_MAP, Scene.EXPLORATION_CHAPTER):
                    stats.chapters_completed += 1
                    return None, end_scene
                continue

            # 当前画面已无目标普通怪时，若 BOSS 已在视野内直接开打，省去 6 步空扫走廊耗时
            if self.config.attack_boss:
                visible_bosses = self._detect_bosses(screen)
                if visible_bosses:
                    if self._engage_boss(visible_bosses[0]):
                        end_scene = self._handle_battle(stats)
                        stats.battles_completed += 1
                        self._compute_stamina_consumed(stats)
                        if end_scene == Scene.EXPLORATION_STAGE:
                            end_scene = self._collect_boss_chests()
                        if end_scene in (Scene.EXPLORATION_MAP, Scene.EXPLORATION_CHAPTER):
                            stats.chapters_completed += 1
                            return None, end_scene
                    continue

            self._walk_one_step(direction)
            stats.walk_steps += 1
            steps_in_current_dir += 1

            if steps_in_current_dir >= target_steps:
                direction = "left" if direction == "right" else "right"
                steps_in_current_dir = 0
                empty_sweeps += 1
                target_steps = self._next_sweep_steps()
                if empty_sweeps >= self.config.max_empty_sweeps:
                    # 普通目标怪已全部清完：最后寻找并击杀 BOSS，随后点宝箱自动退出
                    if self.config.attack_boss:
                        boss_result = self._hunt_and_fight_boss(stats, direction)
                        if boss_result is not None:
                            return boss_result
                    if (
                        self.config.repeat_chapter
                        and self.config.exit_when_no_target_monsters
                    ):
                        exited_scene = self.exit_stage()
                        if exited_scene in (
                            Scene.EXPLORATION_CHAPTER,
                            Scene.EXPLORATION_MAP,
                        ):
                            stats.chapters_completed += 1
                            return None, exited_scene
                    return StopReason.NO_MORE_MONSTERS, Scene.EXPLORATION_STAGE

    def run(self) -> ExplorationStats:
        """执行可重复刷章的完整探索流程，返回带有明确停止原因与现场数据的统计对象。"""
        stats = ExplorationStats()
        self.stats = stats
        self._preset_team_applied = False
        self._battle_prepare_preset_applied = False
        self._stamina_drop_streak = 0
        self._task_recovery_count = 0

        while True:
            scene = self._wait_for_scenes(
                (
                    Scene.EXPLORATION_CHAPTER,
                    Scene.EXPLORATION_STAGE,
                    Scene.EXPLORATION_MAP,
                )
            )

            if scene == Scene.EXPLORATION_MAP and self.config.repeat_chapter:
                if self._reopen_chapter_from_map():
                    scene = Scene.EXPLORATION_CHAPTER

            stop_reason = self._check_stop_conditions(scene, stats)
            if stop_reason is not None:
                stats.stop_reason = stop_reason
                stats.stopped_scene = scene
                logger.info(
                    "探索触发停止条件: %s（轮数=%d, 战斗=%d, 消耗体力=%d, 突破券=%s）",
                    stop_reason.value,
                    stats.chapters_completed,
                    stats.battles_completed,
                    stats.stamina_consumed,
                    stats.last_realm_tickets,
                )
                return stats

            if scene == Scene.EXPLORATION_CHAPTER:
                if (
                    self.config.max_chapters > 0
                    and stats.chapters_entered >= self.config.max_chapters
                ):
                    stats.stop_reason = StopReason.MAX_CHAPTERS_REACHED
                    stats.stopped_scene = scene
                    return stats
                if not self.enter_chapter():
                    stats.stop_reason = StopReason.FAILED_TO_ENTER_CHAPTER
                    stats.stopped_scene = scene
                    return stats
                stats.chapters_entered += 1
                scene = Scene.EXPLORATION_STAGE

            if scene == Scene.EXPLORATION_STAGE:
                stage_stop, end_scene = self._run_stage_loop(stats)
                if stage_stop is not None:
                    stats.stop_reason = stage_stop
                    stats.stopped_scene = end_scene
                    return stats

                post_stop = self._check_stop_conditions(end_scene, stats)
                if post_stop is not None:
                    stats.stop_reason = post_stop
                    stats.stopped_scene = end_scene
                    return stats

                if not self.config.repeat_chapter:
                    stats.stop_reason = StopReason.MAX_CHAPTERS_REACHED
                    stats.stopped_scene = end_scene
                    return stats
                continue

            if (
                hasattr(self.bot, "navigate_to")
                and self._task_recovery_count < 3
            ):
                self._task_recovery_count += 1
                logger.warning(
                    "探索主循环处于意外场景 %s，尝试自动恢复并导航回探索大地图 (%d/3)",
                    scene.name,
                    self._task_recovery_count,
                )
                try:
                    self.bot.navigate_to(Scene.EXPLORATION_MAP)
                    continue
                except Exception:
                    pass

            stats.stop_reason = StopReason.UNSUPPORTED_SCENE
            stats.stopped_scene = scene
            stats.detail = f"unsupported_start_scene:{scene.name}"
            return stats
