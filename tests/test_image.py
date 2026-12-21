import numpy as np
import pytest

from onmyoji.image import find_image
from onmyoji.types.types import Point


def make_textured_image(height: int, width: int, seed: int) -> np.ndarray:
    """用固定随机种子生成带纹理的 BGR 图像，保证方差不为 0 且每次测试结果完全可复现。"""
    rng = np.random.default_rng(seed)
    return rng.integers(0, 256, size=(height, width, 3), dtype=np.uint8)


@pytest.fixture
def screen() -> np.ndarray:
    """300x400（高x宽）的带纹理背景图。"""
    return make_textured_image(height=300, width=400, seed=1)


@pytest.fixture
def template() -> np.ndarray:
    """40x60（高x宽）的带纹理模板图。"""
    return make_textured_image(height=40, width=60, seed=2)


@pytest.mark.parametrize(
    "top_left_x, top_left_y",
    [
        (120, 80),   # 画面中间
        (0, 0),      # 左上角边界
        (340, 260),  # 右下角边界（400-60, 300-40）
        (340, 0),    # 右上角边界
        (0, 260),    # 左下角边界
    ],
)
def test_find_image_exact_match_returns_center(screen, template, top_left_x, top_left_y):
    """正常路径与边界位置：把模板贴到画面不同位置，应精确返回模板中心点。"""
    # Arrange：将模板贴到 screen 的指定左上角位置（注意 NumPy 切片是 [y, x]）
    h, w = template.shape[:2]
    screen_with_target = screen.copy()
    screen_with_target[top_left_y : top_left_y + h, top_left_x : top_left_x + w] = template

    # Act
    center = find_image(screen_with_target, template)

    # Assert
    expected = Point(top_left_x + w / 2, top_left_y + h / 2)
    assert center == expected


def test_find_image_same_size_screen_and_template(template):
    """边界情况：画面与模板尺寸完全一致时，应命中整个画面的中心。"""
    h, w = template.shape[:2]

    center = find_image(template.copy(), template)

    assert center == Point(w / 2, h / 2)


def test_find_image_not_found_returns_none(screen, template):
    """未命中路径：模板不在画面中时，应返回 None。"""
    center = find_image(screen, template)

    assert center is None


def test_find_image_respects_threshold(screen, template):
    """阈值控制：模板被噪声干扰后相似度下降，高阈值应返回 None，放宽阈值应能命中。"""
    # Arrange：把模板和噪声按 50% / 50% 混合后贴进画面，制造一个“半相似”区域
    h, w = template.shape[:2]
    noise = make_textured_image(height=h, width=w, seed=99)
    noisy_patch = (0.5 * template + 0.5 * noise).astype(np.uint8)

    x, y = 100, 100
    screen_with_noisy = screen.copy()
    screen_with_noisy[y : y + h, x : x + w] = noisy_patch

    # Act & Assert
    assert find_image(screen_with_noisy, template, threshold=0.95) is None
    assert find_image(screen_with_noisy, template, threshold=0.5) == Point(x + w / 2, y + h / 2)
