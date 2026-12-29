from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Optional

import numpy as np
import pytest

import onmyoji.bot as bot_module
from onmyoji.bot import Bot
from onmyoji.exceptions import TargetNotNavigatedError, TemplateNotExistedError
from onmyoji.graph import Graph
from onmyoji.ocr_engine import OcrResult, OcrTarget
from onmyoji.types.ocr_template import OcrTemplate
from onmyoji.types.scene import Scene, SceneElement
from onmyoji.types.template import Template
from onmyoji.types.types import Point, Size


# =============================================================================
# 测试替身与辅助工具
# =============================================================================


def make_textured_image(height: int, width: int, seed: int) -> np.ndarray:
    """生成固定种子的带纹理 BGR 图像，保证模板匹配方差不为 0 且完全可复现。"""
    rng = np.random.default_rng(seed)
    return rng.integers(0, 256, size=(height, width, 3), dtype=np.uint8)


def paste(base: np.ndarray, patch: np.ndarray, x: int, y: int) -> np.ndarray:
    """将 patch 贴到 base 的 (x, y) 位置，返回新副本。"""
    img = base.copy()
    h, w = patch.shape[:2]
    img[y : y + h, x : x + w] = patch
    return img


def center_of(patch: np.ndarray, x: int, y: int) -> Point:
    """计算贴在 (x, y) 处的模板中心坐标。"""
    h, w = patch.shape[:2]
    return Point(x + w / 2, y + h / 2)


class FakeTemplate(Template):
    """继承 Template 以满足 isinstance 检查，直接提供内存图像而不读磁盘。"""

    def __init__(self, image: np.ndarray) -> None:
        object.__setattr__(self, "path", Path("<memory>"))
        self.__dict__["image"] = image


class FakeCapturer:
    """可控截屏器：按队列依次返回画面，支持运行时切屏模拟页面跳转。"""

    def __init__(self, screens: list[np.ndarray]) -> None:
        self.screens = list(screens)
        self.index = 0
        self.capture_count = 0

    def capture(self) -> np.ndarray:
        self.capture_count += 1
        screen = self.screens[min(self.index, len(self.screens) - 1)]
        if self.index < len(self.screens) - 1:
            self.index += 1
        return screen

    def set_screen(self, screen: np.ndarray) -> None:
        self.screens = [screen]
        self.index = 0


class FakeController:
    """可控控制器：记录所有点击（坐标与区域大小），并支持点击回调。"""

    def __init__(self, on_click: Optional[Callable[[Point, Size], None]] = None) -> None:
        self.clicks: list[tuple[Point, Size]] = []
        self.on_click = on_click

    def click(self, x: Point, clickable_area: Size) -> Point:
        self.clicks.append((x, clickable_area))
        if self.on_click is not None:
            self.on_click(x, clickable_area)
        return x

    def swipe(self, start: Point, end: Point, duration: float = 0.5) -> None:
        pass


class FakeOcrEngine:
    """可控假 OCR 引擎：同时支持 find_text 与 recognize，并记录调用参数。"""

    def __init__(
        self,
        mapping: Optional[dict[str, Point]] = None,
        recognize_result: Optional[list[OcrResult]] = None,
    ) -> None:
        self.mapping: dict[str, Point] = dict(mapping or {})
        self.recognize_result = recognize_result
        self.calls: list[tuple[OcrTarget, np.ndarray]] = []
        self.recognize_calls: list[np.ndarray] = []

    def recognize(self, image: np.ndarray) -> Optional[list[OcrResult]]:
        self.recognize_calls.append(image)
        return self.recognize_result

    def find_text(self, target: OcrTarget, image: np.ndarray) -> Optional[Point]:
        self.calls.append((target, image))
        if target.text is None:
            return None
        if target.is_precise:
            return self.mapping.get(target.text)
        for key, pt in self.mapping.items():
            if target.text in key:
                return pt
        return None


def install_fast_clock(monkeypatch: pytest.MonkeyPatch, step: float = 5.0) -> None:
    """替换 bot 模块时钟为无等待递增假时钟，让超时测试毫秒级完成。"""
    current = 0.0

    def fake_monotonic() -> float:
        nonlocal current
        val = current
        current += step
        return val

    monkeypatch.setattr(bot_module.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(bot_module.time, "sleep", lambda _: None)


# =============================================================================
# 公共测试环境 Fixture：隔离 Bot 依赖的全局映射、场景图与 OCR 引擎
# =============================================================================


@pytest.fixture
def bot_env(monkeypatch: pytest.MonkeyPatch):
    blank_screen = make_textured_image(300, 400, seed=100)

    patches = {
        SceneElement.BTN_START: make_textured_image(30, 40, seed=1),
        SceneElement.SCROLL_COLLAPSED: make_textured_image(30, 40, seed=2),
        SceneElement.SCROLL_EXPANDED: make_textured_image(30, 40, seed=3),
        SceneElement.BTN_SHIKIGAMI_RECORDS: make_textured_image(30, 40, seed=4),
        SceneElement.BTN_RETURN: make_textured_image(30, 40, seed=5),
        SceneElement.LABEL_EVOKE: make_textured_image(30, 40, seed=6),
        SceneElement.LABEL_SHIKIGAMI_RECORDS: make_textured_image(30, 40, seed=7),
        SceneElement.BTN_REALM_RAID: make_textured_image(30, 40, seed=8),
    }
    evoke_versions = [
        make_textured_image(30, 40, seed=20),
        make_textured_image(30, 40, seed=21),
    ]
    ocr_roi = (Point(10, 20), Point(110, 60))
    ocr_template = OcrTemplate(roi=ocr_roi)

    fake_templates = {elem: FakeTemplate(img) for elem, img in patches.items()}
    fake_templates[SceneElement.BTN_EVOKE] = evoke_versions
    fake_templates[SceneElement.LABEL_PRESET] = ocr_template

    fake_scene_targets_map = {
        Scene.COURTYARD: [
            [SceneElement.SCROLL_COLLAPSED],
            [SceneElement.SCROLL_EXPANDED],
        ],
        Scene.TITLE_SCREEN: [SceneElement.BTN_START],
        Scene.EVOKE_ROOM: [SceneElement.LABEL_EVOKE],
        Scene.SHIKIGAMI_RECORDS: [SceneElement.LABEL_SHIKIGAMI_RECORDS],
        Scene.EXPLORATION_MAP: [SceneElement.BTN_REALM_RAID],
    }

    fake_scene_graph = Graph(
        {
            (Scene.TITLE_SCREEN, Scene.COURTYARD): SceneElement.BTN_START,
            (Scene.COURTYARD, Scene.EVOKE_ROOM): SceneElement.BTN_EVOKE,
            (Scene.COURTYARD, Scene.SHIKIGAMI_RECORDS): SceneElement.BTN_SHIKIGAMI_RECORDS,
            (Scene.SHIKIGAMI_RECORDS, Scene.COURTYARD): SceneElement.BTN_RETURN,
            (Scene.EVOKE_ROOM, Scene.COURTYARD): SceneElement.BTN_RETURN,
        }
    )

    fake_ocr = FakeOcrEngine(
        mapping={"预设方案": Point(60, 40)},
        recognize_result=[
            OcrResult(
                text="预设方案",
                box=((0, 0), (100, 0), (100, 40), (0, 40)),
                score=0.99,
            )
        ],
    )

    monkeypatch.setattr(bot_module, "TEMPLATES", fake_templates)
    monkeypatch.setattr(bot_module, "SCENE_TARGETS_MAP", fake_scene_targets_map)
    monkeypatch.setattr(bot_module, "SCENE_GRAPH", fake_scene_graph)
    monkeypatch.setattr(bot_module, "SCENE_ON_SCROLL", [SceneElement.BTN_SHIKIGAMI_RECORDS])
    monkeypatch.setattr(bot_module, "ocr", fake_ocr)
    monkeypatch.setattr(
        bot_module,
        "Courtyard",
        SimpleNamespace(SCROLL_EXPANDED=fake_templates[SceneElement.SCROLL_EXPANDED]),
    )

    return SimpleNamespace(
        blank_screen=blank_screen,
        patches=patches,
        evoke_versions=evoke_versions,
        ocr_roi=ocr_roi,
        ocr=fake_ocr,
        templates=fake_templates,
    )


# =============================================================================
# 第 1 层：元素检测与点击（Template / Sequence / OcrTemplate）
# =============================================================================


def test_exists_scene_element_template_and_sequence(bot_env):
    s_single = paste(bot_env.blank_screen, bot_env.patches[SceneElement.BTN_START], 50, 60)
    s_seq = paste(bot_env.blank_screen, bot_env.evoke_versions[1], 120, 80)

    assert Bot(FakeCapturer([s_single]), FakeController()).exists_scene_element(SceneElement.BTN_START) is True
    assert Bot(FakeCapturer([bot_env.blank_screen]), FakeController()).exists_scene_element(SceneElement.BTN_START) is False
    assert Bot(FakeCapturer([s_seq]), FakeController()).exists_scene_element(SceneElement.BTN_EVOKE) is True
    assert Bot(FakeCapturer([bot_env.blank_screen]), FakeController()).exists_scene_element(SceneElement.BTN_EVOKE) is False


@pytest.mark.parametrize(
    ("text", "is_precise", "expected"),
    [
        ("预设方案", True, True),
        ("预设", True, False),
        ("预设", False, True),
        ("不存在", False, False),
    ],
)
def test_exists_scene_element_ocr_template(bot_env, text, is_precise, expected):
    bot = Bot(FakeCapturer([bot_env.blank_screen]), FakeController())

    assert bot.exists_scene_element(SceneElement.LABEL_PRESET, text=text, is_precise=is_precise) is expected
    assert bot_env.ocr.calls[-1][0] == OcrTarget(text, bot_env.ocr_roi, is_precise)


def test_click_scene_element_single_and_sequence_template(bot_env):
    # 单模板
    patch = bot_env.patches[SceneElement.BTN_START]
    ctrl1 = FakeController()
    clicked1 = Bot(FakeCapturer([paste(bot_env.blank_screen, patch, 80, 90)]), ctrl1).click_scene_element(
        SceneElement.BTN_START
    )
    assert clicked1 == center_of(patch, 80, 90)
    assert ctrl1.clicks == [(clicked1, Size(height=30, width=40))]

    # 多版本序列模板（命中第 2 个版本）
    ver = bot_env.evoke_versions[1]
    ctrl2 = FakeController()
    clicked2 = Bot(FakeCapturer([paste(bot_env.blank_screen, ver, 140, 70)]), ctrl2).click_scene_element(
        SceneElement.BTN_EVOKE
    )
    assert clicked2 == center_of(ver, 140, 70)
    assert ctrl2.clicks == [(clicked2, Size(height=30, width=40))]


@pytest.mark.parametrize(("text", "is_precise"), [("预设方案", True), ("预设", False)])
def test_click_scene_element_ocr_template_succeeds(bot_env, text, is_precise):
    ctrl = FakeController()
    bot = Bot(FakeCapturer([bot_env.blank_screen]), ctrl)

    clicked = bot.click_scene_element(SceneElement.LABEL_PRESET, text=text, is_precise=is_precise)

    assert clicked == Point(60, 40)
    assert ctrl.clicks == [(Point(60, 40), Size(height=20, width=40))]
    assert bot_env.ocr.calls[-1][0] == OcrTarget(text, bot_env.ocr_roi, is_precise)


@pytest.mark.parametrize(
    ("element", "text"),
    [
        (SceneElement.BTN_START, None),          # 单模板未匹配
        (SceneElement.BTN_EVOKE, None),          # 序列模板未匹配
        (SceneElement.LABEL_PRESET, None),       # OcrTemplate 未传 text
        (SceneElement.LABEL_PRESET, "不存在"),    # OcrTemplate 未找到文本
        (SceneElement.BTN_START, "预设方案"),     # 非 OcrTemplate 却传了 text
    ],
)
def test_click_scene_element_raises_when_missing_or_mismatched(bot_env, element, text):
    ctrl = FakeController()
    bot = Bot(FakeCapturer([bot_env.blank_screen]), ctrl)

    with pytest.raises(TemplateNotExistedError):
        bot.click_scene_element(element, text=text)

    assert ctrl.clicks == []


def test_get_current_text_on_scene_element_crops_roi_and_returns_text(bot_env):
    bot = Bot(FakeCapturer([bot_env.blank_screen]), FakeController())

    text = bot.get_current_text_on_scene_element(SceneElement.LABEL_PRESET)

    p1, p2 = bot_env.ocr_roi
    expected_clip = bot_env.blank_screen[p1.y : p2.y, p1.x : p2.x]
    assert text == "预设方案"
    assert len(bot_env.ocr.recognize_calls) == 1
    assert np.array_equal(bot_env.ocr.recognize_calls[0], expected_clip)


def test_get_current_text_on_scene_element_returns_none_when_ocr_empty(bot_env):
    bot_env.ocr.recognize_result = None
    bot = Bot(FakeCapturer([bot_env.blank_screen]), FakeController())

    assert bot.get_current_text_on_scene_element(SceneElement.LABEL_PRESET) is None
    assert len(bot_env.ocr.recognize_calls) == 1


@pytest.mark.parametrize("element", [SceneElement.BTN_START, SceneElement.BTN_EVOKE])
def test_get_current_text_on_scene_element_returns_none_for_non_ocr_element(bot_env, element):
    bot = Bot(FakeCapturer([bot_env.blank_screen]), FakeController())

    assert bot.get_current_text_on_scene_element(element) is None
    assert bot_env.ocr.recognize_calls == []


# =============================================================================
# 第 2 层：场景识别（detect_current_scene）
# =============================================================================


@pytest.mark.parametrize(
    ("trait", "expected_scene"),
    [
        (SceneElement.BTN_START, Scene.TITLE_SCREEN),
        (SceneElement.SCROLL_COLLAPSED, Scene.COURTYARD),
        (SceneElement.SCROLL_EXPANDED, Scene.COURTYARD),
    ],
)
def test_detect_current_scene_matches_single_and_or_groups(bot_env, trait, expected_scene):
    screen = paste(bot_env.blank_screen, bot_env.patches[trait], 30, 40)
    scene, captured = Bot(FakeCapturer([screen]), FakeController()).detect_current_scene()

    assert scene == expected_scene
    assert np.array_equal(captured, screen)


def test_detect_current_scene_requires_all_traits_and_ignores_ocr_trait(bot_env, monkeypatch):
    monkeypatch.setattr(
        bot_module,
        "SCENE_TARGETS_MAP",
        {
            Scene.EVOKE_ROOM: [SceneElement.LABEL_EVOKE, SceneElement.BTN_RETURN],
            Scene.SHIKIGAMI_RECORDS: [SceneElement.LABEL_PRESET],  # OcrTemplate 不参与场景特征匹配
        },
    )
    only_one = paste(bot_env.blank_screen, bot_env.patches[SceneElement.LABEL_EVOKE], 20, 20)
    both = paste(only_one, bot_env.patches[SceneElement.BTN_RETURN], 100, 20)

    assert Bot(FakeCapturer([bot_env.blank_screen]), FakeController()).detect_current_scene()[0] == Scene.UNKNOWN
    assert Bot(FakeCapturer([only_one]), FakeController()).detect_current_scene()[0] == Scene.UNKNOWN
    assert Bot(FakeCapturer([both]), FakeController()).detect_current_scene()[0] == Scene.EVOKE_ROOM


# =============================================================================
# 第 3 层：等待与超时（wait_for_scene / wait_for_scene_element / wait_and_click）
# =============================================================================


def test_wait_for_scene_retries_and_times_out(bot_env, monkeypatch):
    install_fast_clock(monkeypatch, step=1.0)
    title_screen = paste(bot_env.blank_screen, bot_env.patches[SceneElement.BTN_START], 20, 20)
    cap = FakeCapturer([bot_env.blank_screen, bot_env.blank_screen, title_screen])
    Bot(cap, FakeController()).wait_for_scene(Scene.TITLE_SCREEN, timeout=10.0, interval=0.5)
    assert cap.capture_count == 3

    install_fast_clock(monkeypatch, step=5.0)
    with pytest.raises(TimeoutError):
        Bot(FakeCapturer([bot_env.blank_screen]), FakeController()).wait_for_scene(
            Scene.TITLE_SCREEN, timeout=10.0, interval=0.5
        )


def test_wait_for_scene_element_template_sequence_and_errors(bot_env, monkeypatch):
    install_fast_clock(monkeypatch, step=1.0)
    patch = bot_env.patches[SceneElement.BTN_RETURN]
    cap = FakeCapturer([bot_env.blank_screen, paste(bot_env.blank_screen, patch, 60, 70)])
    assert Bot(cap, FakeController()).wait_for_scene_element(SceneElement.BTN_RETURN) == center_of(patch, 60, 70)
    assert cap.capture_count == 2

    ver = bot_env.evoke_versions[0]
    assert Bot(
        FakeCapturer([paste(bot_env.blank_screen, ver, 100, 120)]), FakeController()
    ).wait_for_scene_element(SceneElement.BTN_EVOKE) == center_of(ver, 100, 120)

    # OcrTemplate 不支持 wait_for_scene_element，应直接抛 TimeoutError
    with pytest.raises(TimeoutError):
        Bot(FakeCapturer([bot_env.blank_screen]), FakeController()).wait_for_scene_element(
            SceneElement.LABEL_PRESET
        )

    # 普通模板一直未出现 -> 超时
    install_fast_clock(monkeypatch, step=5.0)
    with pytest.raises(TimeoutError):
        Bot(FakeCapturer([bot_env.blank_screen]), FakeController()).wait_for_scene_element(
            SceneElement.BTN_RETURN, timeout=10.0
        )


def test_wait_and_click_scene_element_succeeds_and_timeout_no_click(bot_env, monkeypatch):
    install_fast_clock(monkeypatch, step=1.0)
    patch = bot_env.patches[SceneElement.BTN_START]
    ctrl = FakeController()
    clicked = Bot(
        FakeCapturer([bot_env.blank_screen, paste(bot_env.blank_screen, patch, 40, 50)]), ctrl
    ).wait_and_click_scene_element(SceneElement.BTN_START)
    assert clicked == center_of(patch, 40, 50)
    assert len(ctrl.clicks) == 1

    install_fast_clock(monkeypatch, step=5.0)
    ctrl_timeout = FakeController()
    with pytest.raises(TimeoutError):
        Bot(FakeCapturer([bot_env.blank_screen]), ctrl_timeout).wait_and_click_scene_element(
            SceneElement.BTN_START, timeout=10.0
        )
    assert ctrl_timeout.clicks == []


# =============================================================================
# 第 4 层：单步跳转与多跳导航（_goto_next_scene / navigate_to）
# =============================================================================


def test_navigate_to_same_scene_and_non_neighbor_guard(bot_env):
    title_screen = paste(bot_env.blank_screen, bot_env.patches[SceneElement.BTN_START], 20, 20)
    ctrl = FakeController()
    bot = Bot(FakeCapturer([title_screen]), ctrl)

    bot.navigate_to(Scene.TITLE_SCREEN)
    with pytest.raises(TargetNotNavigatedError):
        bot._goto_next_scene(Scene.EVOKE_ROOM)

    assert ctrl.clicks == []


def test_navigate_to_multi_hop_succeeds(bot_env, monkeypatch):
    """多跳导航：TITLE_SCREEN -> COURTYARD -> EVOKE_ROOM。"""
    install_fast_clock(monkeypatch, step=1.0)

    btn_start = bot_env.patches[SceneElement.BTN_START]
    btn_evoke = bot_env.evoke_versions[0]
    title_screen = paste(bot_env.blank_screen, btn_start, 20, 20)
    courtyard_screen = paste(
        paste(bot_env.blank_screen, bot_env.patches[SceneElement.SCROLL_COLLAPSED], 100, 20),
        btn_evoke,
        200,
        20,
    )
    evoke_screen = paste(bot_env.blank_screen, bot_env.patches[SceneElement.LABEL_EVOKE], 100, 100)

    start_center = center_of(btn_start, 20, 20)
    evoke_center = center_of(btn_evoke, 200, 20)
    cap = FakeCapturer([title_screen])

    def on_click(pt: Point, _size: Size) -> None:
        if pt == start_center:
            cap.set_screen(courtyard_screen)
        elif pt == evoke_center:
            cap.set_screen(evoke_screen)

    ctrl = FakeController(on_click=on_click)
    Bot(cap, ctrl).navigate_to(Scene.EVOKE_ROOM)

    assert [pt for pt, _ in ctrl.clicks] == [start_center, evoke_center]


def test_navigate_to_courtyard_scroll_target_expands_scroll_first(bot_env, monkeypatch):
    """庭院卷轴收起时前往卷轴内目标（式神录），应先展开卷轴再点击入口。"""
    install_fast_clock(monkeypatch, step=1.0)

    scroll_collapsed = bot_env.patches[SceneElement.SCROLL_COLLAPSED]
    btn_shikigami = bot_env.patches[SceneElement.BTN_SHIKIGAMI_RECORDS]
    courtyard_collapsed = paste(bot_env.blank_screen, scroll_collapsed, 100, 20)
    courtyard_expanded = paste(
        paste(bot_env.blank_screen, bot_env.patches[SceneElement.SCROLL_EXPANDED], 180, 20),
        btn_shikigami,
        20,
        100,
    )
    shikigami_screen = paste(
        bot_env.blank_screen, bot_env.patches[SceneElement.LABEL_SHIKIGAMI_RECORDS], 180, 100
    )

    scroll_center = center_of(scroll_collapsed, 100, 20)
    shikigami_center = center_of(btn_shikigami, 20, 100)
    cap = FakeCapturer([courtyard_collapsed])

    def on_click(pt: Point, _size: Size) -> None:
        if pt == scroll_center:
            cap.set_screen(courtyard_expanded)
        elif pt == shikigami_center:
            cap.set_screen(shikigami_screen)

    ctrl = FakeController(on_click=on_click)
    Bot(cap, ctrl).navigate_to(Scene.SHIKIGAMI_RECORDS)

    assert [pt for pt, _ in ctrl.clicks] == [scroll_center, shikigami_center]


def test_navigate_to_recovers_after_failed_hop(bot_env, monkeypatch):
    """首次点击未切屏时，应重新检测当前场景并重试，最终到达目标。"""
    install_fast_clock(monkeypatch, step=5.0)

    btn_start = bot_env.patches[SceneElement.BTN_START]
    title_screen = paste(bot_env.blank_screen, btn_start, 20, 20)
    courtyard_screen = paste(bot_env.blank_screen, bot_env.patches[SceneElement.SCROLL_COLLAPSED], 100, 20)
    start_center = center_of(btn_start, 20, 20)

    cap = FakeCapturer([title_screen])
    attempts = 0

    def on_click(pt: Point, _size: Size) -> None:
        nonlocal attempts
        if pt == start_center:
            attempts += 1
            if attempts >= 2:
                cap.set_screen(courtyard_screen)

    Bot(cap, FakeController(on_click=on_click)).navigate_to(Scene.COURTYARD)
    assert attempts == 2


def test_navigate_to_raises_on_unknown_start_or_stuck_scene(bot_env, monkeypatch):
    install_fast_clock(monkeypatch, step=5.0)

    with pytest.raises(TargetNotNavigatedError):
        Bot(FakeCapturer([bot_env.blank_screen]), FakeController()).navigate_to(Scene.EVOKE_ROOM)

    title_screen = paste(bot_env.blank_screen, bot_env.patches[SceneElement.BTN_START], 20, 20)
    with pytest.raises(TargetNotNavigatedError):
        Bot(FakeCapturer([title_screen]), FakeController()).navigate_to(Scene.EVOKE_ROOM)


def test_expand_courtyard_retries_click_and_accepts_visible_target(bot_env, monkeypatch):
    """验证庭院卷轴首次点击未展开时会自动重试，且若目标按钮已可见则即使卷轴图标未匹配也能继续。"""
    install_fast_clock(monkeypatch, step=1.5)

    collapsed = paste(
        bot_env.blank_screen, bot_env.patches[SceneElement.SCROLL_COLLAPSED], 180, 20
    )
    # 故意不贴 SCROLL_EXPANDED，仅贴目标按钮 BTN_SHIKIGAMI_RECORDS（模拟红点遮挡卷轴图标但式神录已可见）
    target_visible_only = paste(
        bot_env.blank_screen, bot_env.patches[SceneElement.BTN_SHIKIGAMI_RECORDS], 20, 120
    )
    records_screen = paste(
        bot_env.blank_screen, bot_env.patches[SceneElement.LABEL_SHIKIGAMI_RECORDS], 100, 100
    )

    scroll_center = center_of(bot_env.patches[SceneElement.SCROLL_COLLAPSED], 180, 20)
    records_btn_center = center_of(bot_env.patches[SceneElement.BTN_SHIKIGAMI_RECORDS], 20, 120)

    cap = FakeCapturer([collapsed])
    scroll_clicks = 0

    def on_click(pt: Point, _size: Size) -> None:
        nonlocal scroll_clicks
        if pt == scroll_center:
            scroll_clicks += 1
            if scroll_clicks >= 2:
                cap.set_screen(target_visible_only)
        elif pt == records_btn_center:
            cap.set_screen(records_screen)

    Bot(cap, FakeController(on_click=on_click)).navigate_to(Scene.SHIKIGAMI_RECORDS)
    assert scroll_clicks == 2


def test_expand_courtyard_failure_raises_target_not_navigated_error(bot_env, monkeypatch):
    """验证庭院卷轴彻底无法展开时抛出 TargetNotNavigatedError 而非未捕获的 RuntimeError。"""
    install_fast_clock(monkeypatch, step=5.0)
    collapsed = paste(
        bot_env.blank_screen, bot_env.patches[SceneElement.SCROLL_COLLAPSED], 180, 20
    )
    with pytest.raises(TargetNotNavigatedError):
        Bot(FakeCapturer([collapsed]), FakeController()).navigate_to(Scene.SHIKIGAMI_RECORDS)


def test_find_image_with_roi_returns_full_screen_coordinates_and_falls_back(bot_env):
    """验证 find_image 在指定 ROI 时返回全局坐标，且 ROI 过小时安全回退全图匹配。"""
    from onmyoji.image import find_image

    patch = bot_env.patches[SceneElement.BTN_START]
    screen = paste(bot_env.blank_screen, patch, 220, 150)

    # 精确 ROI 命中并返回全局中心点
    hit = find_image(screen, patch, roi=(Point(200, 130), Point(300, 220)))
    assert hit == center_of(patch, 220, 150)

    # 错误 ROI 不命中
    miss = find_image(screen, patch, roi=(Point(0, 0), Point(100, 100)))
    assert miss is None

    # ROI 小于模板尺寸时安全回退全图搜索
    fallback = find_image(screen, patch, roi=(Point(0, 0), Point(10, 10)))
    assert fallback == center_of(patch, 220, 150)


def test_wait_and_click_reuses_matched_frame_without_second_capture(bot_env, monkeypatch):
    """验证 wait_and_click_scene_element 匹配后直接点击，不再触发二次截屏。"""
    install_fast_clock(monkeypatch, step=1.0)
    patch = bot_env.patches[SceneElement.BTN_START]
    cap = FakeCapturer([paste(bot_env.blank_screen, patch, 40, 50)])
    ctrl = FakeController()

    clicked = Bot(cap, ctrl).wait_and_click_scene_element(SceneElement.BTN_START)
    assert clicked == center_of(patch, 40, 50)
    assert cap.capture_count == 1
    assert len(ctrl.clicks) == 1


def test_detect_current_scene_prioritizes_overlay_over_cached_parent_scene(bot_env, monkeypatch):
    """验证缓存了上一帧父场景后，若叠加弹窗（如邮箱）出现，仍能优先识别出弹窗。"""
    mail_patch = make_textured_image(30, 40, seed=99)
    bot_env.templates[SceneElement.LABEL_MAIL] = FakeTemplate(mail_patch)
    monkeypatch.setattr(
        bot_module,
        "SCENE_TARGETS_MAP",
        {
            Scene.MAIL: [SceneElement.LABEL_MAIL],
            Scene.COURTYARD: [[SceneElement.SCROLL_COLLAPSED]],
        },
    )
    courtyard_screen = paste(
        bot_env.blank_screen, bot_env.patches[SceneElement.SCROLL_COLLAPSED], 100, 20
    )
    courtyard_with_mail = paste(courtyard_screen, mail_patch, 200, 20)

    cap = FakeCapturer([courtyard_screen, courtyard_with_mail])
    bot = Bot(cap, FakeController())

    assert bot.detect_current_scene()[0] == Scene.COURTYARD
    assert bot.detect_current_scene()[0] == Scene.MAIL


def test_get_current_text_on_scene_element_joins_split_ocr_boxes_in_reading_order(bot_env):
    """验证 RapidOCR 将同一数值拆分为多个框（如 '1' + '.9万' + '+'）时按阅读顺序拼接，不再截断为 '1'。"""
    bot_env.ocr.recognize_result = [
        OcrResult(text=".9万", box=((24, 6), (72, 6), (72, 30), (24, 30)), score=0.99),
        OcrResult(text="1", box=((6, 6), (22, 6), (22, 30), (6, 30)), score=0.99),
        OcrResult(text="+", box=((76, 8), (92, 8), (92, 28), (76, 28)), score=0.90),
    ]
    bot = Bot(FakeCapturer([bot_env.blank_screen]), FakeController())

    assert bot.get_current_text_on_scene_element(SceneElement.LABEL_PRESET) == "1.9万+"


def test_get_current_text_on_scene_element_deduplicates_overlapping_ocr_subboxes(bot_env):
    """验证 RapidOCR 偶发输出重叠子框（如 '4.1万' 与重叠的 '4'）时自动去重，不拼成 '44.1万+'。"""
    bot_env.ocr.recognize_result = [
        OcrResult(text="4.1万", box=((34, 0), (104, 0), (104, 44), (34, 44)), score=0.96),
        OcrResult(text="4", box=((20, 7), (45, 7), (45, 38), (20, 38)), score=0.99),
        OcrResult(text="+", box=((110, 9), (134, 9), (134, 43), (110, 43)), score=0.83),
    ]
    bot = Bot(FakeCapturer([bot_env.blank_screen]), FakeController())

    assert bot.get_current_text_on_scene_element(SceneElement.LABEL_PRESET) == "4.1万+"


def test_courtyard_mapping_has_skin_independent_fallbacks_and_theme3_scroll():
    """验证庭院场景包含皮肤无关锚点兜底，且卷轴展开模板包含第三套青绿山水主题。"""
    from onmyoji.mapping import SCENE_TARGETS_MAP as REAL_SCENE_TARGETS_MAP
    from onmyoji.mapping import TEMPLATES as REAL_TEMPLATES
    from onmyoji.scenes import Courtyard as RealCourtyard

    courtyard_groups = REAL_SCENE_TARGETS_MAP[Scene.COURTYARD]
    assert [SceneElement.BTN_EXPLORATION, SceneElement.BTN_MAIL] in courtyard_groups
    assert [SceneElement.BTN_SHIKIGAMI_RECORDS, SceneElement.BTN_MAIL] in courtyard_groups
    assert RealCourtyard.SCROLL_EXPANDED_THEME3 in REAL_TEMPLATES[SceneElement.SCROLL_EXPANDED]


def test_unknown_blank_dismiss_zones_avoid_courtyard_avatar_and_bottom_nav():
    """验证未知场景空白点击区避开庭院左上角玩家头像与底部导航栏，避免误点打开设置弹窗。"""
    for center, size in Bot._UNKNOWN_BLANK_DISMISS_ZONES:
        half_w = size.width / 2
        half_h = size.height / 2
        # 不得落入庭院左上角头像区 (0..160, 0..170)
        in_avatar = (center.x - half_w < 160) and (center.y - half_h < 170)
        assert not in_avatar, f"Blank dismiss zone {center} overlaps courtyard avatar!"
        # 不得落入底部导航栏 (y > 740)
        assert center.y + half_h <= 740, f"Blank dismiss zone {center} overlaps bottom nav!"


def test_title_screen_to_courtyard_dismisses_popup_during_unknown_loading(bot_env, monkeypatch):
    """验证登录页点击进入庭院后若遇开屏公告/未知加载弹窗，超过阈值会自动点击关闭并成功进入庭院。"""
    install_fast_clock(monkeypatch, step=0.5)

    btn_start = bot_env.patches[SceneElement.BTN_START]
    title_screen = paste(bot_env.blank_screen, btn_start, 20, 20)
    courtyard_screen = paste(
        bot_env.blank_screen, bot_env.patches[SceneElement.SCROLL_COLLAPSED], 100, 20
    )
    start_center = center_of(btn_start, 20, 20)
    cap = FakeCapturer([title_screen])

    def on_click(pt: Point, _size: Size) -> None:
        if pt == start_center:
            # 点完登录按钮后进入未知加载/弹窗画面
            cap.set_screen(bot_env.blank_screen)
        else:
            # 自动关闭弹窗/点空白区后进入庭院
            cap.set_screen(courtyard_screen)

    ctrl = FakeController(on_click=on_click)
    Bot(cap, ctrl).navigate_to(Scene.COURTYARD)

    assert len(ctrl.clicks) == 2
    assert ctrl.clicks[0][0] == start_center
    assert ctrl.clicks[1][0] == Bot._UNKNOWN_BLANK_DISMISS_ZONES[0][0]



