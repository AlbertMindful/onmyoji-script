"""庭院卷轴与式神录多主题皮肤兼容回归测试。"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from onmyoji.assets.path import AssetsPath
from onmyoji.bot import Bot
from onmyoji.mapping import TEMPLATES
from onmyoji.tasks.equip_souls import find_equip_button_for_row
from onmyoji.types.scene import Scene, SceneElement
from onmyoji.types.template import Template
from onmyoji.types.types import Point, Size

CAPTURES_DIR = Path(__file__).resolve().parents[1] / "captures"
CAP_SHIKI = CAPTURES_DIR / "snap_20261223_214330_640.png"
CAP_PRESET_1 = CAPTURES_DIR / "snap_20261223_214334_816.png"
CAP_PRESET_2 = CAPTURES_DIR / "snap_20261223_214341_617.png"
CAP_CY_EXP = CAPTURES_DIR / "snap_20261223_214350_601.png"
CAP_CY_COL = CAPTURES_DIR / "snap_20261223_214353_759.png"

_THEME2_CAPTURES_EXIST = all(
    p.exists() for p in (CAP_SHIKI, CAP_PRESET_1, CAP_PRESET_2, CAP_CY_EXP, CAP_CY_COL)
)


class _DummyCapturer:
    def __init__(self, frames: list[np.ndarray]) -> None:
        self._frames = list(frames)
        self._idx = 0

    def capture(self) -> np.ndarray:
        frame = self._frames[min(self._idx, len(self._frames) - 1)]
        if self._idx < len(self._frames) - 1:
            self._idx += 1
        return frame


class _DummyController:
    def __init__(self) -> None:
        self.clicks: list[Point] = []

    def click(self, point: Point, area: Size | None = None) -> Point:
        self.clicks.append(point)
        return point


def test_theme2_templates_registered_and_exist() -> None:
    multi_elements = (
        SceneElement.SCROLL_EXPANDED,
        SceneElement.SCROLL_COLLAPSED,
        SceneElement.BTN_ONMYOJI,
        SceneElement.BTN_FRIENDS,
        SceneElement.BTN_TALISMAN_PASS,
        SceneElement.BTN_SHOP,
        SceneElement.BTN_GUILD,
        SceneElement.BTN_TEAM,
        SceneElement.BTN_WAREHOUSE,
        SceneElement.BTN_TRAVEL_INN,
        SceneElement.BTN_COLLECTION,
        SceneElement.LABEL_MY_SHIKIGAMI,
        SceneElement.LABEL_PRESET_PANEL,
        SceneElement.BTN_PRESET_EQUIP,
        SceneElement.BTN_SHIKIGAMI_SEARCH,
        SceneElement.BTN_SHIKIGAMI_FILTER,
    )
    for elem in multi_elements:
        entry = TEMPLATES[elem]
        assert isinstance(entry, tuple) and len(entry) >= 2
        for tmpl in entry:
            assert isinstance(tmpl, Template)
            assert tmpl.path.exists(), f"Missing asset: {tmpl.path}"


def test_default_theme_courtyard_and_shikigami_still_detected() -> None:
    for path, expected in (
        (AssetsPath.COURTYARD_EXPANDED, Scene.COURTYARD),
        (AssetsPath.COURTYARD_COLLAPSED, Scene.COURTYARD),
        (AssetsPath.SHIKIGAMI_RECORDS, Scene.SHIKIGAMI_RECORDS),
    ):
        img = cv2.imread(str(path))
        bot = Bot(_DummyCapturer([img]), _DummyController())
        scene, _ = bot.detect_current_scene()
        assert scene is expected


@pytest.mark.skipif(not _THEME2_CAPTURES_EXIST, reason="缺少新主题实机截图")
def test_theme2_courtyard_and_shikigami_captures() -> None:
    cy_exp = cv2.imread(str(CAP_CY_EXP))
    cy_col = cv2.imread(str(CAP_CY_COL))
    shiki = cv2.imread(str(CAP_SHIKI))
    preset1 = cv2.imread(str(CAP_PRESET_1))
    preset2 = cv2.imread(str(CAP_PRESET_2))

    # 1) 场景识别（含新卷轴展开/收起、新式神录与新队伍预设弹窗）
    for img, expected in (
        (cy_exp, Scene.COURTYARD),
        (cy_col, Scene.COURTYARD),
        (shiki, Scene.SHIKIGAMI_RECORDS),
        (preset1, Scene.SHIKIGAMI_PRESET),
        (preset2, Scene.SHIKIGAMI_PRESET),
    ):
        bot = Bot(_DummyCapturer([img]), _DummyController())
        scene, _ = bot.detect_current_scene()
        assert scene is expected

    # 2) 新卷轴展开/收起互斥识别与自动展开逻辑
    ctrl = _DummyController()
    bot_expand = Bot(_DummyCapturer([cy_col, cy_exp]), ctrl, sleep_fn=lambda _: None)
    assert bot_expand.exists_scene_element(SceneElement.SCROLL_COLLAPSED, screen=cy_col)
    assert not bot_expand.exists_scene_element(SceneElement.SCROLL_EXPANDED, screen=cy_col)
    expanded = bot_expand._expand_courtyard(cy_col, target_element=SceneElement.BTN_SHIKIGAMI_RECORDS)
    assert bot_expand.exists_scene_element(SceneElement.SCROLL_EXPANDED, screen=expanded)
    assert len(ctrl.clicks) == 1

    # 3) 新卷轴 10 个底部按钮均可识别
    bot_cy = Bot(_DummyCapturer([cy_exp]), _DummyController())
    for elem in (
        SceneElement.BTN_SHIKIGAMI_RECORDS,
        SceneElement.BTN_ONMYOJI,
        SceneElement.BTN_FRIENDS,
        SceneElement.BTN_TALISMAN_PASS,
        SceneElement.BTN_SHOP,
        SceneElement.BTN_GUILD,
        SceneElement.BTN_TEAM,
        SceneElement.BTN_WAREHOUSE,
        SceneElement.BTN_TRAVEL_INN,
        SceneElement.BTN_COLLECTION,
    ):
        assert bot_cy.exists_scene_element(elem, screen=cy_exp), f"{elem.name} not matched"

    # 4) 新式神录队伍预设一键装备图标识别
    for row_y in (195, 388, 581, 774):
        pt = find_equip_button_for_row(preset2, row_y)
        assert abs(pt.x - 1240) <= 5
        assert abs(pt.y - row_y) <= 5
