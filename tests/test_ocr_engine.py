from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
import pytest

import onmyoji.ocr_engine as ocr_module
from onmyoji.ocr_engine import OcrResult, OcrTarget, RapidOcrEngine
from onmyoji.types.types import Point


ASSETS_DIR = Path(__file__).resolve().parent.parent / "src" / "onmyoji" / "assets"

FONT_CANDIDATES = (
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
)


def _load_cjk_font(font_size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """加载支持中文的系统字体，找不到时回退到 Pillow 默认字体。"""
    for font_path in FONT_CANDIDATES:
        if Path(font_path).exists():
            return ImageFont.truetype(font_path, size=font_size)
    return ImageFont.load_default()


def make_text_image(
    text: str,
    width: int = 300,
    height: int = 100,
    bg_color: tuple[int, int, int] = (30, 30, 30),
    text_color: tuple[int, int, int] = (245, 245, 245),
    font_size: int = 20,
) -> np.ndarray:
    """在内存中渲染一张带清晰文字的 OpenCV BGR 图像（不依赖磁盘素材）。"""
    pil_img = Image.new("RGB", (width, height), color=bg_color)
    draw = ImageDraw.Draw(pil_img)
    font = _load_cjk_font(font_size)

    bbox = draw.textbbox((0, 0), text, font=font)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]
    x = (width - text_w) // 2
    y = (height - text_h) // 2 - bbox[1]
    draw.text((x, y), text, fill=text_color, font=font)

    rgb = np.asarray(pil_img)
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def make_blank_image(
    height: int = 100,
    width: int = 200,
    color: tuple[int, int, int] = (40, 40, 40),
) -> np.ndarray:
    """生成不含任何文字的纯色 BGR 图像。"""
    return np.full((height, width, 3), color, dtype=np.uint8)


def load_asset_roi(filename: str, roi: tuple[int, int, int, int]) -> np.ndarray:
    """从 src/onmyoji/assets/ 读取真实整图并按 (x1, y1, x2, y2) 裁剪 ROI，用于集成测试。"""
    img_path = ASSETS_DIR / filename
    if not img_path.exists():
        pytest.skip(f"本地缺少素材文件: {img_path}")
    img = cv2.imread(str(img_path))
    assert img is not None, f"无法读取素材文件: {img_path}"
    x1, y1, x2, y2 = roi
    return img[y1:y2, x1:x2].copy()


class FakeRapidOCR:
    """轻量假 RapidOCR：模拟 rapidocr_onnxruntime.RapidOCR 的调用协议，免加载真实模型。

    raw_result 格式与真实 RapidOCR 返回的第一个元素一致：
      - 无文字：None
      - 有文字：[[[[x1, y1], [x2, y2], [x3, y3], [x4, y4]], "文本", 0.99], ...]
    """

    def __init__(self, raw_result: list[Any] | None = None) -> None:
        self.raw_result = raw_result
        self.called_images: list[np.ndarray] = []

    def __call__(self, image: np.ndarray):
        self.called_images.append(image)
        if self.raw_result is None:
            return None, None
        return self.raw_result, [0.001, 0.001, 0.001]


@pytest.fixture
def make_mocked_engine(monkeypatch: pytest.MonkeyPatch):
    """工厂 fixture：构造一个底层被 FakeRapidOCR 替换的 RapidOcrEngine（毫秒级单元测试用）。

    用法：
        engine, fake_ocr = make_mocked_engine(raw_result=[...])
    """

    def _factory(raw_result: list[Any] | None = None) -> tuple[RapidOcrEngine, FakeRapidOCR]:
        fake = FakeRapidOCR(raw_result=raw_result)
        monkeypatch.setattr(ocr_module, "RapidOCR", lambda: fake)
        engine = RapidOcrEngine()
        return engine, fake

    return _factory


@pytest.fixture(scope="module")
def real_ocr_engine() -> RapidOcrEngine:
    """模块级复用的真实 RapidOcrEngine（整个测试文件只加载一次 ONNX 模型）。"""
    return RapidOcrEngine()


@pytest.fixture
def sample_box() -> list[list[float]]:
    """一个标准的四点文本框示例（左上、右上、右下、左下）。"""
    return [[10.0, 20.0], [110.0, 20.0], [110.0, 60.0], [10.0, 60.0]]

@pytest.fixture
def sample_roi() -> tuple[Point, Point]:
    return Point(0, 0), Point(100, 100)


def test_recognize_returns_none_when_no_text(make_mocked_engine):
    """单元测试：底层 OCR 返回 None 时，recognize 应返回 None。"""
    engine, _ = make_mocked_engine()
    assert engine.recognize(make_blank_image()) is None


def test_recognize_single_text_result(make_mocked_engine, sample_box):
    """单元测试：底层 OCR 返回单条文本时，验证 recognize 返回的数据结构与字段值。"""
    expected = [sample_box, '式神录', 0.75]
    engine, _ = make_mocked_engine(raw_result=[list(expected),])
    result = engine.recognize(make_blank_image())
    assert result[0] == OcrResult(expected[1], expected[0], expected[2])


def test_recognize_multiple_text_results(make_mocked_engine, sample_box):
    """单元测试：底层 OCR 返回多条文本时，验证 recognize 的处理行为。"""

    expected_text = ['式神录', '召唤']
    expected = [[sample_box, text, 0.75] for text in expected_text]

    engine, _ = make_mocked_engine(raw_result=expected)
    result = engine.recognize(make_blank_image())

    assert result == [OcrResult(box=box, text=text, score=score) for box, text, score in expected]



def test_real_ocr_on_synthetic_chinese_text(real_ocr_engine):
    """集成测试：用 make_text_image 在内存中生成中文图，跑真实 RapidOcrEngine。"""
    image1 = make_text_image("式神录")
    result = real_ocr_engine.recognize(image1)
    assert result[0].text == "式神录"

    lines = ["式神录\n", "我的式神\n", "召唤\n"]
    image2 = make_text_image(''.join(lines))
    result = real_ocr_engine.recognize(image2)
    for [text, _, _], expected in zip(result, lines):
        assert text == expected.strip()

def test_real_ocr_on_game_screenshot_roi(real_ocr_engine):
    """集成测试：用 load_asset_roi 读取真实游戏截图局部区域，跑真实 RapidOcrEngine。"""
    image = load_asset_roi('button_wanted_quests.png', (0, 0, 59, 64))
    result = real_ocr_engine.recognize(image)
    assert result[0].text == '封'

    image = load_asset_roi('label_preset.png', (0, 0, 81, 39))
    result = real_ocr_engine.recognize(image)
    assert result[0].text == '预设'

def test_find_text_return_none_when_no_finding(make_mocked_engine, sample_roi):
    engine, _ = make_mocked_engine()
    target = OcrTarget(text='hello', roi=sample_roi)
    assert engine.find_text(target, make_blank_image()) is None

def test_find_text_return_center_point_when_found(make_mocked_engine, sample_box, sample_roi):
    engine, _ = make_mocked_engine(
        raw_result=[[sample_box, "式神录", 0.99]]
    )
    target1 = OcrTarget(text='式神录', roi=sample_roi)
    assert engine.find_text(target1, make_blank_image()) == Point(60, 40)

    shifted_box = [[x + 10, y + 10] for x, y in sample_box]
    engine, _ = make_mocked_engine(
        raw_result=[[shifted_box, "召唤", 0.8]]
    )
    target2 = OcrTarget(text='召唤', roi=sample_roi)
    assert engine.find_text(target2, make_blank_image()) == Point(70, 50)
