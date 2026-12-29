import cv2
import numpy as np
import pytest

from onmyoji.types.template import Template


@pytest.fixture
def sample_image_path(tmp_path):
    """在临时目录中生成一张 40x60 的测试图片，测试结束后 pytest 会自动清理。"""
    img_path = tmp_path / "sample.png"
    img = np.full((40, 60, 3), (255, 0, 0), dtype=np.uint8)
    cv2.imwrite(str(img_path), img)
    return img_path


def test_image_loads_valid_png_with_expected_shape_and_pixels(sample_image_path):
    """正常路径：给定存在的 PNG 路径，应正确读取为 ndarray 且尺寸和像素值一致。"""
    # Arrange（准备）
    template = Template(path=sample_image_path)

    # Act（执行）
    loaded = template.image

    # Assert（断言）
    assert isinstance(loaded, np.ndarray)
    assert loaded.shape == (40, 60, 3)
    assert np.all(loaded == (255, 0, 0))


@pytest.mark.parametrize(
    "height, width",
    [
        (10, 10),
        (32, 64),
        (100, 50),
    ],
)
def test_image_loads_various_dimensions(tmp_path, height, width):
    """参数化测试：验证不同宽高的图片都能正确加载。"""
    # Arrange
    img_path = tmp_path / f"img_{height}x{width}.png"
    img = np.zeros((height, width, 3), dtype=np.uint8)
    cv2.imwrite(str(img_path), img)
    template = Template(path=img_path)

    # Act
    loaded = template.image

    # Assert
    assert loaded.shape[:2] == (height, width)


def test_image_is_cached_and_only_reads_disk_once(sample_image_path, monkeypatch):
    """行为测试：首次访问后应缓存结果，后续访问不再重复调用 cv2.imdecode。"""
    # Arrange：用 monkeypatch 包装 cv2.imdecode，统计它被调用的次数
    call_count = 0
    real_imdecode = cv2.imdecode

    def counting_imdecode(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return real_imdecode(*args, **kwargs)

    monkeypatch.setattr(cv2, "imdecode", counting_imdecode)
    template = Template(path=sample_image_path)

    # Act
    first = template.image
    second = template.image

    # Assert
    assert first is second
    assert call_count == 1


def test_image_raises_file_not_found_when_path_missing(tmp_path):
    """异常路径：当图片文件不存在时，应按约定抛出 FileNotFoundError。"""
    # Arrange
    missing_path = tmp_path / "does_not_exist.png"
    template = Template(path=missing_path)

    # Act & Assert
    with pytest.raises(FileNotFoundError):
        _ = template.image


def test_rotated_images_is_cached_and_only_reads_disk_once(sample_image_path, monkeypatch):
    """rotated_images应该只调用一次generator"""
    template = Template(path=sample_image_path)
    call_count = 0

    def counting_generate_rotated_images(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return Template.generate_rotated_templates

    monkeypatch.setattr(Template, "generate_rotated_templates", counting_generate_rotated_images)

    template.rotated_images
    template.rotated_images
    template.rotated_images

    assert call_count == 1
