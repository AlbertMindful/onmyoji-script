"""Exploration OCR parsers and OpenCV icon/buff/chest vision detectors."""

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
from onmyoji.tasks.exploration_parts.models import (_BUFF_ELEMENT_MAP, _BUFF_SCALES, _INT_PATTERN, _RATIO_PATTERN, _STAMINA_WAN_PATTERN)  # noqa: F401

from onmyoji.tasks.exploration_parts.models import (
    _BUFF_SCALES,
    _INT_PATTERN,
    _RATIO_PATTERN,
    _STAMINA_WAN_PATTERN,
)

def parse_stamina(text: Optional[str]) -> Optional[int]:
    """解析体力 OCR 文本，支持 '4.1万'、'16521'、'120/100' 等格式。"""
    if not text:
        return None
    cleaned = text.replace(",", "").replace(" ", "")
    wan_match = _STAMINA_WAN_PATTERN.search(cleaned)
    if wan_match:
        return int(round(float(wan_match.group(1)) * 10000))
    head = cleaned.split("/", 1)[0]
    match = _INT_PATTERN.search(head)
    if not match:
        return None
    return int(match.group(1))


def parse_realm_tickets(text: Optional[str]) -> Optional[tuple[int, int]]:
    """解析结界突破券 OCR 文本，如 '30/30' -> (30, 30)，过滤明显截断或图标杂字误识。"""
    if not text:
        return None
    cleaned = text.replace(" ", "")
    match = _RATIO_PATTERN.search(cleaned)
    if not match:
        return None
    curr, cap = int(match.group(1)), int(match.group(2))
    if cap < 10 or curr > cap + 5:
        return None
    return curr, cap


def find_all_battle_icons(
    screen: np.ndarray,
    icon_template: np.ndarray,
    threshold: float = 0.78,
    min_distance: int = 60,
) -> list[Point]:
    """在当前画面上定位全部交叉双剑战斗图标中心点（带非极大值抑制）。"""
    if (
        screen.shape[0] < icon_template.shape[0]
        or screen.shape[1] < icon_template.shape[1]
    ):
        return []
    result = cv2.matchTemplate(screen, icon_template, cv2.TM_CCOEFF_NORMED)
    th, tw = icon_template.shape[:2]
    ys, xs = np.where(result >= threshold)
    candidates = sorted(
        (
            (float(result[y, x]), int(x + tw // 2), int(y + th // 2))
            for y, x in zip(ys, xs)
        ),
        reverse=True,
    )
    centers: list[Point] = []
    for _, cx, cy in candidates:
        if all(
            abs(cx - pt.x) > min_distance or abs(cy - pt.y) > min_distance
            for pt in centers
        ):
            centers.append(Point(cx, cy))
    return centers


def _multiscale_best_score(
    roi: np.ndarray,
    template: np.ndarray,
    scales: tuple[float, ...] = _BUFF_SCALES,
) -> float:
    rh, rw = roi.shape[:2]
    th, tw = template.shape[:2]
    best = 0.0
    for scale in scales:
        nh = max(12, int(round(th * scale)))
        nw = max(12, int(round(tw * scale)))
        if nh >= rh or nw >= rw:
            continue
        interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
        scaled = cv2.resize(template, (nw, nh), interpolation=interp)
        res = cv2.matchTemplate(roi, scaled, cv2.TM_CCOEFF_NORMED)
        score = float(res.max())
        if score > best:
            best = score
    return best


def _extract_monster_buff_roi(screen: np.ndarray, icon_center: Point) -> np.ndarray:
    """截取怪物战斗图标正下方的 3D 环绕 buff 区域。"""
    h, w = screen.shape[:2]
    x1 = max(0, icon_center.x - 180)
    x2 = min(w, icon_center.x + 180)
    y1 = max(0, icon_center.y + 40)
    y2 = min(h, icon_center.y + 270)
    return screen[y1:y2, x1:x2]


def detect_monsters_with_buffs(
    screen: np.ndarray,
    *,
    icon_template: Optional[np.ndarray] = None,
    buff_templates: Optional[dict[MonsterBuff, np.ndarray]] = None,
    battle_icon_threshold: float = 0.78,
    buff_threshold: float = 0.62,
) -> list[MonsterCandidate]:
    """在单帧探索画面中识别所有怪物及其环绕奖励 buff（每只怪最多保留得分最高的 2 种）。"""
    if icon_template is None:
        tmpl = TEMPLATES[SceneElement.ICON_EXPLORE_BATTLE]
        assert isinstance(tmpl, Template)
        icon_template = tmpl.image

    if buff_templates is None:
        buff_templates = {}
        for buff, elem in _BUFF_ELEMENT_MAP.items():
            tmpl = TEMPLATES[elem]
            assert isinstance(tmpl, Template)
            buff_templates[buff] = tmpl.image

    centers = find_all_battle_icons(
        screen, icon_template, threshold=battle_icon_threshold
    )
    monsters: list[MonsterCandidate] = []
    for center in centers:
        roi = _extract_monster_buff_roi(screen, center)
        scores: dict[MonsterBuff, float] = {}
        for buff, tmpl_img in buff_templates.items():
            scores[buff] = _multiscale_best_score(roi, tmpl_img)

        matched_buffs = [
            buff
            for buff, score in sorted(
                scores.items(), key=lambda kv: kv[1], reverse=True
            )
            if score >= buff_threshold
        ][:2]
        monsters.append(
            MonsterCandidate(
                battle_icon_center=center,
                buffs=frozenset(matched_buffs),
                buff_scores=scores,
            )
        )
    return monsters


_REWARD_BAND_Y1 = 180
_REWARD_BAND_Y2 = 420


def detect_reward_realm_tickets(
    screen: np.ndarray,
    *,
    ticket_template: Optional[np.ndarray] = None,
    ocr_fn: Optional[Callable[[np.ndarray], Optional[str]]] = None,
    threshold: float = 0.78,
    min_distance: int = 80,
) -> int:
    """识别战斗胜利奖励界面中掉落的结界突破券总数量（无数字角标时默认按 1 张计）。"""
    if screen is None or screen.ndim < 2:
        return 0
    h, w = screen.shape[:2]
    if h < _REWARD_BAND_Y2 or w < 200:
        return 0

    if ticket_template is None:
        tmpl = TEMPLATES.get(SceneElement.ICON_REWARD_REALM_TICKET)
        if not isinstance(tmpl, Template) or not tmpl.path.exists():
            return 0
        ticket_template = tmpl.image

    th, tw = ticket_template.shape[:2]
    band = screen[_REWARD_BAND_Y1:_REWARD_BAND_Y2, :]
    if band.shape[0] < th or band.shape[1] < tw:
        return 0

    res = cv2.matchTemplate(band, ticket_template, cv2.TM_CCOEFF_NORMED)
    ys, xs = np.where(res >= threshold)
    if len(xs) == 0:
        return 0

    candidates = sorted(
        ((float(res[y, x]), int(x), int(y) + _REWARD_BAND_Y1) for y, x in zip(ys, xs)),
        reverse=True,
    )
    matched_locs: list[tuple[int, int]] = []
    for _, mx, my in candidates:
        if all(
            abs(mx - ox) > min_distance or abs(my - oy) > min_distance
            for ox, oy in matched_locs
        ):
            matched_locs.append((mx, my))

    total = 0
    for mx, my in matched_locs:
        # 突破券卡片右下角数量角标区域（相对 108x80 内核模板左上角偏移）
        y1 = min(h, my + 76)
        y2 = min(h, my + 130)
        x1 = min(w, mx + 47)
        x2 = min(w, mx + 126)
        count = 1
        if y2 > y1 and x2 > x1:
            crop = screen[y1:y2, x1:x2]
            raw_text: Optional[str] = None
            if ocr_fn is not None:
                raw_text = ocr_fn(crop)
            else:
                ocr_res = ocr.recognize(crop)
                if ocr_res:
                    raw_text = "".join(item.text for item in ocr_res)
            if raw_text:
                m = _INT_PATTERN.search(raw_text.replace(" ", ""))
                if m:
                    parsed = int(m.group(1))
                    if 1 <= parsed <= 30:
                        count = parsed
        total += count
    return total


_CHEST_BAND_Y1 = 150
_CHEST_BAND_Y2 = 760


def find_all_boss_icons(
    screen: np.ndarray,
    icon_template: Optional[np.ndarray] = None,
    threshold: float = 0.78,
    min_distance: int = 80,
) -> list[Point]:
    """在探索走廊画面中定位 BOSS 专属战斗图标中心点。"""
    if screen is None or screen.ndim < 2:
        return []
    if icon_template is None:
        tmpl = TEMPLATES.get(SceneElement.ICON_EXPLORE_BOSS)
        if not isinstance(tmpl, Template) or not tmpl.path.exists():
            return []
        icon_template = tmpl.image
    return find_all_battle_icons(
        screen, icon_template, threshold=threshold, min_distance=min_distance
    )


def find_all_chest_icons(
    screen: np.ndarray,
    icon_template: Optional[np.ndarray] = None,
    threshold: float = 0.80,
    min_distance: int = 70,
) -> list[Point]:
    """在探索走廊地面区域定位打完 BOSS 后掉落的宝箱图标中心点。"""
    if screen is None or screen.ndim < 2:
        return []
    h = screen.shape[0]
    if h < _CHEST_BAND_Y2:
        return []
    if icon_template is None:
        tmpl = TEMPLATES.get(SceneElement.ICON_EXPLORE_CHEST)
        if not isinstance(tmpl, Template) or not tmpl.path.exists():
            return []
        icon_template = tmpl.image
    band = screen[_CHEST_BAND_Y1:_CHEST_BAND_Y2, :]
    pts = find_all_battle_icons(
        band, icon_template, threshold=threshold, min_distance=min_distance
    )
    return [Point(pt.x, pt.y + _CHEST_BAND_Y1) for pt in pts]

