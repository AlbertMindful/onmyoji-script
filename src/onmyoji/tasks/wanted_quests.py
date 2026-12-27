"""悬赏封印自动完成模块（通过「前往」快速跳转，并复用各内置副本运行器执行战斗）。"""

from __future__ import annotations

from dataclasses import dataclass, field
import enum
import math
import random
import re
import time
from typing import Any, Callable, Optional, Sequence

import numpy as np

from ..bot import Bot
from ..exceptions import TemplateNotExistedError
from ..logger import get_logger
from ..ocr_engine import ocr as ocr_engine
from ..types.scene import Scene, SceneElement
from ..types.types import Point, Size
from .awakening_zone import (
    AwakeningDungeon,
    AwakeningZoneConfig,
    AwakeningZoneRunner,
    normalize_awakening_stage,
)
from .exploration import ExplorationConfig, ExplorationRunner

BattlePrepareHook = Callable[[Bot], None]
from .secret_zone import SecretZoneConfig, SecretZoneRunner, normalize_secret_stage
from .shikigami_challenge import ShikigamiChallengeConfig, ShikigamiChallengeRunner
from .soul_zone import SoulDungeon, SoulZoneConfig, SoulZoneRunner

logger = get_logger(__name__)

# 悬赏封印主页（Scene.WANTED_QUESTS）4 张悬赏卡片水平列区间与点击中心
WANTED_CARD_SLOTS: tuple[tuple[int, int, Point], ...] = (
    (145, 455, Point(305, 450)),
    (480, 790, Point(640, 450)),
    (815, 1125, Point(975, 450)),
    (1150, 1460, Point(1310, 450)),
)
WANTED_CARDS_ROI: tuple[int, int, int, int] = (140, 175, 1470, 760)

# 悬赏详情弹窗（Scene.WANTED_QUESTS_DETAIL）右侧目标与出处列表区域
WANTED_DETAIL_HEADER_ROI: tuple[int, int, int, int] = (785, 195, 1280, 305)
WANTED_DETAIL_SOURCES_ROI: tuple[int, int, int, int] = (785, 320, 1470, 725)
WANTED_DETAIL_SCROLL_START: Point = Point(1100, 640)
WANTED_DETAIL_SCROLL_END: Point = Point(1100, 370)

# 奖励弹窗安全点击区
REWARD_DISMISS_CENTER: Point = Point(1440, 640)
REWARD_DISMISS_SIZE: Size = Size(140, 110)

_PROGRESS_RE = re.compile(r"(\d+)\s*/\s*(\d+)")
_TARGET_RE = re.compile(r"击败\s*(\d+)\s*个?\s*(.+)")
_COUNT_RE = re.compile(r"数量\s*[:：]\s*(\d+)")


class WantedSourceType(enum.Enum):
    SHIKIGAMI_CHALLENGE = "shikigami_challenge"
    SECRET_ZONE = "secret_zone"
    EXPLORATION = "exploration"
    SOUL_ZONE = "soul_zone"
    AWAKENING_ZONE = "awakening_zone"
    DEMON_SEAL = "demon_seal"
    UNKNOWN = "unknown"

    @property
    def label(self) -> str:
        return {
            WantedSourceType.SHIKIGAMI_CHALLENGE: "式神碎片",
            WantedSourceType.SECRET_ZONE: "秘闻",
            WantedSourceType.EXPLORATION: "探索",
            WantedSourceType.SOUL_ZONE: "御魂",
            WantedSourceType.AWAKENING_ZONE: "觉醒",
            WantedSourceType.DEMON_SEAL: "妖气",
            WantedSourceType.UNKNOWN: "其他",
        }[self]


DEFAULT_SOURCE_PRIORITY: tuple[WantedSourceType, ...] = (
    WantedSourceType.SHIKIGAMI_CHALLENGE,
    WantedSourceType.SECRET_ZONE,
    WantedSourceType.SOUL_ZONE,
    WantedSourceType.AWAKENING_ZONE,
    WantedSourceType.EXPLORATION,
)


@dataclass(frozen=True)
class WantedCardSnapshot:
    """悬赏主页单张卡片的解析结果。"""

    slot_index: int
    target_name: str
    done: int
    total: int
    click_point: Point
    claimable: bool = False

    @property
    def remaining(self) -> int:
        return max(0, self.total - self.done)

    @property
    def is_completed(self) -> bool:
        return self.total > 0 and self.done >= self.total


@dataclass(frozen=True)
class WantedSourceCandidate:
    """悬赏详情弹窗中单条出处行的解析结果。"""

    source_type: WantedSourceType
    location: str
    count: int
    go_point: Point
    recommended: bool = False
    raw_text: str = ""


@dataclass(frozen=True)
class WantedDetailSnapshot:
    """悬赏详情弹窗的整体解析结果。"""

    target_name: str
    done: int
    total: int
    sources: tuple[WantedSourceCandidate, ...]

    @property
    def remaining(self) -> int:
        return max(0, self.total - self.done)


class WantedQuestsStopReason(enum.Enum):
    ALL_COMPLETED = "all_completed"
    NO_SUPPORTED_SOURCE = "no_supported_source"
    MAX_BOUNTIES_REACHED = "max_bounties_reached"
    MAX_BATTLES_REACHED = "max_battles_reached"
    INSUFFICIENT_STAMINA = "insufficient_stamina"
    UNSUPPORTED_SCENE = "unsupported_scene"
    INTERRUPTED = "interrupted"


@dataclass(frozen=True)
class WantedQuestsConfig:
    """悬赏封印自动完成配置。

    Attributes:
        skip_demon_seal: 是否跳过「妖气封印」出处（默认 True，优先选择单人副本）。
        allow_challenge_ticket: 是否允许使用挑战券打「式神碎片」（默认 True）。
        max_bounties: 本次最多处理的悬赏个数（默认 4，即全部 4 个悬赏）。
        max_battles: 本次总战斗次数上限，``0`` 表示不限制。
        preset_team: 战斗队伍预设（支持 ``"分组/队伍"`` 或 ``"队伍名"``，留空则沿用各副本当前阵容）。
        source_priority: 可选出处优先级顺序，默认优先效率高且单人稳定的副本。
    """

    skip_demon_seal: bool = True
    allow_challenge_ticket: bool = True
    max_bounties: int = 4
    max_battles: int = 0
    preset_team: str = ""
    source_priority: tuple[WantedSourceType, ...] = DEFAULT_SOURCE_PRIORITY
    action_retries: int = 3
    scene_wait_timeout: float = 12.0
    poll_interval: float = 0.25
    click_delay_range: tuple[float, float] = (0.35, 0.65)
    max_source_scrolls: int = 2
    max_loops: int = 20


@dataclass
class WantedQuestsStats:
    """悬赏封印运行统计结果。"""

    bounties_completed: int = 0
    bounties_skipped: int = 0
    rewards_claimed: int = 0
    battles_completed: int = 0
    battles_lost: int = 0
    stamina_consumed: int = 0
    tickets_consumed: int = 0
    delegated_runs: list[str] = field(default_factory=list)
    skipped_targets: list[str] = field(default_factory=list)
    stop_reason: Optional[WantedQuestsStopReason] = None
    stopped_scene: Scene = Scene.UNKNOWN
    detail: str = ""


def classify_source_tag(tag_text: str) -> WantedSourceType:
    """将悬赏出处标签文本映射为 WantedSourceType。"""
    cleaned = str(tag_text or "").strip()
    if "式神" in cleaned or "碎片" in cleaned or "挑战" in cleaned:
        return WantedSourceType.SHIKIGAMI_CHALLENGE
    if "秘闻" in cleaned:
        return WantedSourceType.SECRET_ZONE
    if "探索" in cleaned:
        return WantedSourceType.EXPLORATION
    if "御魂" in cleaned:
        return WantedSourceType.SOUL_ZONE
    if "觉醒" in cleaned:
        return WantedSourceType.AWAKENING_ZONE
    if "妖气" in cleaned:
        return WantedSourceType.DEMON_SEAL
    return WantedSourceType.UNKNOWN


def parse_wanted_cards(screen: np.ndarray) -> list[WantedCardSnapshot]:
    """解析悬赏封印主页（Scene.WANTED_QUESTS）上的悬赏卡片。"""
    x1, y1, x2, y2 = WANTED_CARDS_ROI
    crop = screen[y1:y2, x1:x2]
    res = ocr_engine.recognize(crop)
    if not res:
        return []

    slot_texts: dict[int, list[tuple[int, str]]] = {i: [] for i in range(len(WANTED_CARD_SLOTS))}
    for item in res:
        box = item.box
        cleaned = str(item.text or "").strip()
        if not cleaned:
            continue
        xs = [float(p[0]) + x1 for p in box]
        ys = [float(p[1]) + y1 for p in box]
        cx = int(sum(xs) / len(xs))
        cy = int(sum(ys) / len(ys))
        for idx, (sx1, sx2, _) in enumerate(WANTED_CARD_SLOTS):
            if sx1 <= cx <= sx2:
                slot_texts[idx].append((cy, cleaned))
                break

    cards: list[WantedCardSnapshot] = []
    for idx, (_, _, click_pt) in enumerate(WANTED_CARD_SLOTS):
        items = sorted(slot_texts[idx], key=lambda item: item[0])
        if not items:
            continue
        done, total = 0, 0
        target_name = ""
        claimable = False
        has_progress = False
        for _, txt in items:
            if "领取" in txt or "完成" in txt:
                claimable = True
            m_prog = _PROGRESS_RE.search(txt)
            if m_prog and not has_progress:
                done = int(m_prog.group(1))
                total = int(m_prog.group(2))
                has_progress = True
            m_tgt = _TARGET_RE.search(txt)
            if m_tgt and not target_name:
                target_name = m_tgt.group(2).strip()
                if not has_progress:
                    total = int(m_tgt.group(1))
        if not target_name and items:
            # 兜底取卡片顶部竖排名称
            for cy, txt in items:
                if cy < 380 and len(txt) <= 8 and not _PROGRESS_RE.search(txt):
                    target_name = txt
                    break
        if has_progress or target_name or claimable:
            cards.append(
                WantedCardSnapshot(
                    slot_index=idx,
                    target_name=target_name or f"悬赏{idx + 1}",
                    done=done,
                    total=total,
                    click_point=click_pt,
                    claimable=claimable or (total > 0 and done >= total),
                )
            )
    return cards


def parse_wanted_detail(screen: np.ndarray) -> WantedDetailSnapshot:
    """解析悬赏详情弹窗（Scene.WANTED_QUESTS_DETAIL）的目标进度与出处列表。"""
    # 1. 解析顶部目标与进度
    hx1, hy1, hx2, hy2 = WANTED_DETAIL_HEADER_ROI
    h_res = ocr_engine.recognize(screen[hy1:hy2, hx1:hx2])
    target_name = ""
    done, total = 0, 0
    for item in (h_res or []):
        txt = str(item.text or "").strip()
        m_tgt = _TARGET_RE.search(txt)
        if m_tgt:
            total = int(m_tgt.group(1))
            target_name = m_tgt.group(2).strip()
        m_prog = _PROGRESS_RE.search(txt)
        if m_prog:
            done = int(m_prog.group(1))
            total = int(m_prog.group(2))

    # 2. 解析出处列表行
    sx1, sy1, sx2, sy2 = WANTED_DETAIL_SOURCES_ROI
    s_res = ocr_engine.recognize(screen[sy1:sy2, sx1:sx2])
    boxes: list[tuple[int, int, str]] = []
    rec_ys: list[int] = []
    for item in (s_res or []):
        box = item.box
        txt = str(item.text or "").strip()
        if not txt:
            continue
        xs = [float(p[0]) + sx1 for p in box]
        ys = [float(p[1]) + sy1 for p in box]
        cx = int(sum(xs) / len(xs))
        cy = int(sum(ys) / len(ys))
        if txt in ("推荐", "推"):
            rec_ys.append(cy)
            continue
        boxes.append((cx, cy, txt))

    # 按 y 坐标聚类为行（行距约 94px，聚类容差 42px）
    rows: list[list[tuple[int, int, str]]] = []
    for item in sorted(boxes, key=lambda b: b[1]):
        if not rows or abs(item[1] - rows[-1][0][1]) > 42:
            rows.append([item])
        else:
            rows[-1].append(item)

    candidates: list[WantedSourceCandidate] = []
    for row in rows:
        row_sorted = sorted(row, key=lambda b: b[0])
        row_cy = int(sum(b[1] for b in row_sorted) / len(row_sorted))
        raw_joined = " ".join(b[2] for b in row_sorted)

        tag_text = ""
        desc_parts: list[str] = []
        go_point: Optional[Point] = None

        for cx, cy, txt in row_sorted:
            if "前往" in txt:
                go_point = Point(cx, cy)
            elif cx < 940 and not tag_text:
                tag_text = txt
            else:
                desc_parts.append(txt)

        if not tag_text and not desc_parts:
            continue

        source_type = classify_source_tag(tag_text)
        desc = "".join(desc_parts)
        count = 1
        m_cnt = _COUNT_RE.search(desc)
        if m_cnt:
            count = max(1, int(m_cnt.group(1)))
            location = re.sub(r"[\(（]\s*数量\s*[:：]\s*\d+\s*[\)）]", "", desc).strip()
        else:
            location = desc.strip()

        if go_point is None:
            go_point = Point(1380, row_cy)

        recommended = any(abs(ry - (row_cy - 30)) <= 35 for ry in rec_ys)
        candidates.append(
            WantedSourceCandidate(
                source_type=source_type,
                location=location,
                count=count,
                go_point=go_point,
                recommended=recommended,
                raw_text=raw_joined,
            )
        )

    return WantedDetailSnapshot(
        target_name=target_name,
        done=done,
        total=total,
        sources=tuple(candidates),
    )


def select_best_source(
    candidates: Sequence[WantedSourceCandidate],
    remaining: int,
    *,
    skip_demon_seal: bool = True,
    allow_challenge_ticket: bool = True,
    priority: Sequence[WantedSourceType] = DEFAULT_SOURCE_PRIORITY,
) -> Optional[WantedSourceCandidate]:
    """根据策略与效率选出最佳悬赏出处。"""
    rem = max(1, int(remaining))
    priority_map = {src: idx for idx, src in enumerate(priority)}

    eligible: list[WantedSourceCandidate] = []
    for cand in candidates:
        if cand.source_type is WantedSourceType.UNKNOWN:
            continue
        if cand.source_type is WantedSourceType.DEMON_SEAL and skip_demon_seal:
            continue
        if (
            cand.source_type is WantedSourceType.SHIKIGAMI_CHALLENGE
            and not allow_challenge_ticket
        ):
            continue
        if cand.source_type not in priority_map:
            continue
        eligible.append(cand)

    if not eligible:
        return None

    def _score(cand: WantedSourceCandidate) -> tuple[int, int, int]:
        rounds = math.ceil(rem / max(1, cand.count))
        prio = priority_map.get(cand.source_type, 99)
        return (rounds, prio, -cand.count)

    return min(eligible, key=_score)


def parse_source_target(
    source_type: WantedSourceType,
    location: str,
) -> dict[str, Any]:
    """将悬赏出处文案解析为对应内置副本配置的参数字典。"""
    loc = str(location or "").strip()
    if source_type is WantedSourceType.SECRET_ZONE:
        parts = re.split(r"[·•\-\s]+", loc, maxsplit=1)
        zone_name = parts[0].strip() if parts else ""
        stage = normalize_secret_stage(parts[1]) if len(parts) > 1 else ""
        return {"zone_name": zone_name, "stage": stage}

    if source_type is WantedSourceType.SHIKIGAMI_CHALLENGE:
        return {"chapter_name": loc}

    if source_type is WantedSourceType.EXPLORATION:
        return {"chapter_name": loc}

    if source_type is WantedSourceType.SOUL_ZONE:
        dungeon = SoulDungeon.OROCHI
        if "业原火" in loc:
            dungeon = SoulDungeon.SOUGENBI
        elif "日轮" in loc or "卑弥呼" in loc:
            dungeon = SoulDungeon.HIMIKO
        elif "永生之海" in loc:
            dungeon = SoulDungeon.SEA
        stage = loc
        for prefix in ("御魂", "八岐大蛇", "业原火", "日轮之陨", "永生之海", "·", "•"):
            stage = stage.replace(prefix, "")
        stage = stage.strip() or "十层"
        return {"dungeon": dungeon, "stage": stage}

    if source_type is WantedSourceType.AWAKENING_ZONE:
        dungeon = AwakeningDungeon.FIRE
        if "风" in loc:
            dungeon = AwakeningDungeon.WIND
        elif "水" in loc:
            dungeon = AwakeningDungeon.WATER
        elif "雷" in loc:
            dungeon = AwakeningDungeon.THUNDER
        parts = re.split(r"[·•\-\s]+", loc)
        stage = normalize_awakening_stage(parts[-1]) if len(parts) > 1 else "十层"
        return {"dungeon": dungeon, "stage": stage}

    return {}


class WantedQuestsRunner:
    """悬赏封印自动完成运行器（复用各内置副本运行器接口执行战斗）。"""

    def __init__(
        self,
        bot: Bot,
        config: Optional[WantedQuestsConfig] = None,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
        time_fn: Callable[[], float] = time.monotonic,
        rng: Optional[random.Random] = None,
        on_battle_prepare: Optional[BattlePrepareHook] = None,
        secret_zone_runner_factory: Callable[..., Any] = SecretZoneRunner,
        shikigami_challenge_runner_factory: Callable[..., Any] = ShikigamiChallengeRunner,
        exploration_runner_factory: Callable[..., Any] = ExplorationRunner,
        soul_zone_runner_factory: Callable[..., Any] = SoulZoneRunner,
        awakening_zone_runner_factory: Callable[..., Any] = AwakeningZoneRunner,
    ) -> None:
        self.bot = bot
        self.config = config or WantedQuestsConfig()
        self._sleep = sleep_fn
        self._now = time_fn
        self._rng = rng or random.Random()
        self._on_battle_prepare = on_battle_prepare
        self._secret_zone_factory = secret_zone_runner_factory
        self._shikigami_challenge_factory = shikigami_challenge_runner_factory
        self._exploration_factory = exploration_runner_factory
        self._soul_zone_factory = soul_zone_runner_factory
        self._awakening_zone_factory = awakening_zone_runner_factory
        self.stats: Optional[WantedQuestsStats] = None

    def _human_pause(self, delay_range: tuple[float, float]) -> None:
        lo, hi = delay_range
        if hi <= 0:
            return
        duration = lo if hi <= lo else self._rng.uniform(lo, hi)
        if duration > 0:
            self._sleep(duration)

    def _wait_for_scenes_with_frame(
        self,
        targets: Sequence[Scene],
        timeout: Optional[float] = None,
    ) -> tuple[Scene, Optional[np.ndarray]]:
        limit = self.config.scene_wait_timeout if timeout is None else timeout
        deadline = self._now() + limit
        last_scene = Scene.UNKNOWN
        last_screen: Optional[np.ndarray] = None
        while True:
            last_scene, last_screen = self.bot.detect_current_scene()
            if last_scene in targets:
                return last_scene, last_screen
            if self._now() >= deadline:
                return last_scene, last_screen
            self._sleep(self.config.poll_interval)

    def _ensure_wanted_quests_scene(self) -> tuple[Scene, Optional[np.ndarray]]:
        scene, screen = self._wait_for_scenes_with_frame(
            (Scene.WANTED_QUESTS, Scene.WANTED_QUESTS_DETAIL),
            timeout=2.5,
        )
        if scene == Scene.WANTED_QUESTS_DETAIL:
            try:
                self.bot.click_scene_element(SceneElement.BTN_REALM_CLOSE)
            except TemplateNotExistedError:
                pass
            self._human_pause(self.config.click_delay_range)
            scene, screen = self._wait_for_scenes_with_frame(
                (Scene.WANTED_QUESTS,), timeout=4.0
            )
            if scene == Scene.WANTED_QUESTS:
                return scene, screen

        if scene == Scene.WANTED_QUESTS:
            return scene, screen

        if hasattr(self.bot, "navigate_to"):
            try:
                self.bot.navigate_to(Scene.WANTED_QUESTS)
            except Exception as exc:
                logger.warning("导航回悬赏封印失败: %s", exc)
            return self._wait_for_scenes_with_frame((Scene.WANTED_QUESTS,), timeout=6.0)

        return scene, screen

    def _claim_completed_cards(
        self,
        cards: Sequence[WantedCardSnapshot],
        stats: WantedQuestsStats,
    ) -> bool:
        """点击已完成的悬赏卡片领取奖励并关闭奖励弹窗。"""
        claimed_any = False
        for card in cards:
            if not (card.is_completed or card.claimable):
                continue
            logger.info("领取已完成悬赏奖励: %s (%d/%d)", card.target_name, card.done, card.total)
            self.bot.controller.click(card.click_point, Size(140, 120))
            self._human_pause(self.config.click_delay_range)
            # 若弹出「获得奖励」弹窗，轻点空白处关闭
            for _ in range(3):
                scene, _ = self.bot.detect_current_scene()
                if scene == Scene.WANTED_QUESTS:
                    break
                if scene == Scene.WANTED_QUESTS_DETAIL:
                    try:
                        self.bot.click_scene_element(SceneElement.BTN_REALM_CLOSE)
                    except TemplateNotExistedError:
                        pass
                    self._human_pause(self.config.click_delay_range)
                    break
                self.bot.controller.click(REWARD_DISMISS_CENTER, REWARD_DISMISS_SIZE)
                self._human_pause(self.config.click_delay_range)
            stats.rewards_claimed += 1
            claimed_any = True
        return claimed_any

    def _delegate_to_builtin_runner(
        self,
        candidate: WantedSourceCandidate,
        rounds: int,
        target_name: str,
        stats: WantedQuestsStats,
    ) -> bool:
        """点击「前往」后，根据实际到达的战斗场景复用对应的内置配置运行器。"""
        self.bot.controller.click(candidate.go_point, Size(72, 36))
        self._human_pause(self.config.click_delay_range)

        expected_scenes = (
            Scene.SECRET_ZONE_DETAIL,
            Scene.SHIKIGAMI_CHALLENGE,
            Scene.EXPLORATION_CHAPTER,
            Scene.EXPLORATION_STAGE,
            Scene.SOUL_ZONE_DETAIL,
            Scene.SOUL_ZONE,
            Scene.AWAKENING_ZONE_DETAIL,
            Scene.AWAKENING_ZONE,
        )
        scene, _ = self._wait_for_scenes_with_frame(expected_scenes, timeout=self.config.scene_wait_timeout)
        params = parse_source_target(candidate.source_type, candidate.location)

        if self.config.max_battles > 0:
            remaining_budget = max(0, self.config.max_battles - stats.battles_completed)
            if remaining_budget <= 0:
                return False
            rounds = min(rounds, remaining_budget)

        common_kwargs: dict[str, Any] = {
            "sleep_fn": self._sleep,
            "time_fn": self._now,
            "on_battle_prepare": self._on_battle_prepare,
        }

        if scene == Scene.SECRET_ZONE_DETAIL or (
            scene == Scene.SECRET_ZONE and candidate.source_type is WantedSourceType.SECRET_ZONE
        ):
            cfg = SecretZoneConfig(
                zone_name=params.get("zone_name", ""),
                stage=params.get("stage", ""),
                use_current_selection=(scene == Scene.SECRET_ZONE_DETAIL),
                max_battles=rounds,
                preset_team=self.config.preset_team,
            )
            runner = self._secret_zone_factory(self.bot, cfg, **common_kwargs)
            res = runner.run()
            stats.battles_completed += getattr(res, "battles_completed", 0)
            stats.battles_lost += getattr(res, "battles_lost", 0)
            stats.stamina_consumed += getattr(res, "stamina_consumed", 0)
            stats.delegated_runs.append(f"秘闻:{candidate.location}x{getattr(res, 'battles_completed', 0)}")
            return getattr(res, "battles_completed", 0) > 0

        if scene == Scene.SHIKIGAMI_CHALLENGE:
            cfg = ShikigamiChallengeConfig(
                chapter_name=params.get("chapter_name", ""),
                shikigami_name=target_name,
                use_current_selection=True,
                max_battles=rounds,
                preset_team=self.config.preset_team,
            )
            runner = self._shikigami_challenge_factory(self.bot, cfg, **common_kwargs)
            res = runner.run()
            stats.battles_completed += getattr(res, "battles_completed", 0)
            stats.battles_lost += getattr(res, "battles_lost", 0)
            stats.tickets_consumed += getattr(res, "tickets_consumed", 0)
            stats.delegated_runs.append(
                f"式神碎片:{candidate.location}x{getattr(res, 'battles_completed', 0)}"
            )
            return getattr(res, "battles_completed", 0) > 0

        if scene in (Scene.EXPLORATION_CHAPTER, Scene.EXPLORATION_STAGE):
            cfg = ExplorationConfig(
                max_chapters=rounds,
                repeat_chapter=(rounds > 1),
                stop_on_realm_tickets_full=False,
                preset_team=self.config.preset_team,
            )
            runner = self._exploration_factory(self.bot, cfg, **common_kwargs)
            res = runner.run()
            stats.battles_completed += getattr(res, "battles_completed", 0)
            stats.battles_lost += getattr(res, "battles_lost", 0)
            stats.stamina_consumed += getattr(res, "stamina_consumed", 0)
            stats.delegated_runs.append(
                f"探索:{candidate.location}x{getattr(res, 'chapters_completed', 0)}"
            )
            return (
                getattr(res, "chapters_completed", 0) > 0
                or getattr(res, "battles_completed", 0) > 0
            )

        if scene in (Scene.SOUL_ZONE_DETAIL, Scene.SOUL_ZONE):
            cfg = SoulZoneConfig(
                dungeon=params.get("dungeon", SoulDungeon.OROCHI),
                stage=params.get("stage", "十层"),
                max_battles=rounds,
                preset_team=self.config.preset_team,
            )
            runner = self._soul_zone_factory(self.bot, cfg, **common_kwargs)
            res = runner.run()
            stats.battles_completed += getattr(res, "battles_completed", 0)
            stats.battles_lost += getattr(res, "battles_lost", 0)
            stats.stamina_consumed += getattr(res, "stamina_consumed", 0)
            stats.delegated_runs.append(
                f"御魂:{candidate.location}x{getattr(res, 'battles_completed', 0)}"
            )
            return getattr(res, "battles_completed", 0) > 0

        if scene in (Scene.AWAKENING_ZONE_DETAIL, Scene.AWAKENING_ZONE):
            cfg = AwakeningZoneConfig(
                dungeon=params.get("dungeon", AwakeningDungeon.FIRE),
                stage=params.get("stage", "十层"),
                max_battles=rounds,
                preset_team=self.config.preset_team,
            )
            runner = self._awakening_zone_factory(self.bot, cfg, **common_kwargs)
            res = runner.run()
            stats.battles_completed += getattr(res, "battles_completed", 0)
            stats.battles_lost += getattr(res, "battles_lost", 0)
            stats.stamina_consumed += getattr(res, "stamina_consumed", 0)
            stats.delegated_runs.append(
                f"觉醒:{candidate.location}x{getattr(res, 'battles_completed', 0)}"
            )
            return getattr(res, "battles_completed", 0) > 0

        logger.warning(
            "悬赏点击「前往」(%s:%s) 后到达未支持的场景 %s，跳过本次委托",
            candidate.source_type.label,
            candidate.location,
            scene.name,
        )
        return False

    def run(self) -> WantedQuestsStats:
        """执行悬赏封印主循环：扫描卡片 -> 选择单人最优出处 -> 委托对应内置副本 -> 回领奖励。"""
        stats = WantedQuestsStats()
        self.stats = stats
        skipped_slots: set[int] = set()

        for _ in range(max(1, self.config.max_loops)):
            scene, screen = self._ensure_wanted_quests_scene()
            if scene != Scene.WANTED_QUESTS or screen is None:
                stats.stop_reason = WantedQuestsStopReason.UNSUPPORTED_SCENE
                stats.stopped_scene = scene
                stats.detail = f"cannot_open_wanted_quests:{scene.name}"
                return stats

            cards = parse_wanted_cards(screen)
            if not cards:
                stats.stop_reason = WantedQuestsStopReason.ALL_COMPLETED
                stats.stopped_scene = Scene.WANTED_QUESTS
                return stats

            # 先领取已完成的悬赏奖励
            if self._claim_completed_cards(cards, stats):
                continue

            if self.config.max_bounties > 0 and stats.bounties_completed >= self.config.max_bounties:
                stats.stop_reason = WantedQuestsStopReason.MAX_BOUNTIES_REACHED
                stats.stopped_scene = Scene.WANTED_QUESTS
                return stats

            if self.config.max_battles > 0 and stats.battles_completed >= self.config.max_battles:
                stats.stop_reason = WantedQuestsStopReason.MAX_BATTLES_REACHED
                stats.stopped_scene = Scene.WANTED_QUESTS
                return stats

            incomplete = [
                c for c in cards if not c.is_completed and c.slot_index not in skipped_slots
            ]
            if not incomplete:
                stats.stop_reason = (
                    WantedQuestsStopReason.NO_SUPPORTED_SOURCE
                    if skipped_slots
                    else WantedQuestsStopReason.ALL_COMPLETED
                )
                stats.stopped_scene = Scene.WANTED_QUESTS
                return stats

            card = incomplete[0]
            logger.info(
                "打开悬赏卡片 [%d]: %s (%d/%d)",
                card.slot_index + 1,
                card.target_name,
                card.done,
                card.total,
            )
            self.bot.controller.click(card.click_point, Size(140, 120))
            self._human_pause(self.config.click_delay_range)

            det_scene, det_screen = self._wait_for_scenes_with_frame(
                (Scene.WANTED_QUESTS_DETAIL,), timeout=5.0
            )
            if det_scene != Scene.WANTED_QUESTS_DETAIL or det_screen is None:
                skipped_slots.add(card.slot_index)
                stats.bounties_skipped += 1
                stats.skipped_targets.append(card.target_name)
                continue

            detail = parse_wanted_detail(det_screen)
            remaining = detail.remaining if detail.total > 0 else card.remaining
            best = select_best_source(
                detail.sources,
                remaining,
                skip_demon_seal=self.config.skip_demon_seal,
                allow_challenge_ticket=self.config.allow_challenge_ticket,
                priority=self.config.source_priority,
            )

            # 若首页 4 条出处无可用单人本，尝试下滑出处列表再查
            scroll_tries = 0
            while best is None and scroll_tries < self.config.max_source_scrolls:
                scroll_tries += 1
                self.bot.controller.swipe(
                    WANTED_DETAIL_SCROLL_START,
                    WANTED_DETAIL_SCROLL_END,
                    duration_ms=360,
                )
                self._sleep(0.45)
                _, det_screen = self.bot.detect_current_scene()
                if det_screen is None:
                    break
                detail = parse_wanted_detail(det_screen)
                best = select_best_source(
                    detail.sources,
                    remaining,
                    skip_demon_seal=self.config.skip_demon_seal,
                    allow_challenge_ticket=self.config.allow_challenge_ticket,
                    priority=self.config.source_priority,
                )

            if best is None:
                logger.info(
                    "悬赏「%s」未找到可用的单人出处（已跳过妖气封印），跳过该卡片",
                    card.target_name,
                )
                skipped_slots.add(card.slot_index)
                stats.bounties_skipped += 1
                stats.skipped_targets.append(card.target_name)
                try:
                    self.bot.click_scene_element(SceneElement.BTN_REALM_CLOSE)
                except TemplateNotExistedError:
                    pass
                self._human_pause(self.config.click_delay_range)
                continue

            rounds = max(1, math.ceil(remaining / max(1, best.count)))
            logger.info(
                "悬赏「%s」剩余 %d，选择 [%s] %s（单次 %d，预计 %d 轮）",
                card.target_name,
                remaining,
                best.source_type.label,
                best.location,
                best.count,
                rounds,
            )
            progressed = self._delegate_to_builtin_runner(
                best,
                rounds,
                detail.target_name or card.target_name,
                stats,
            )
            if progressed:
                stats.bounties_completed += 1
            else:
                skipped_slots.add(card.slot_index)
                stats.bounties_skipped += 1
                stats.skipped_targets.append(card.target_name)

        stats.stop_reason = WantedQuestsStopReason.ALL_COMPLETED
        stats.stopped_scene = Scene.WANTED_QUESTS
        return stats
