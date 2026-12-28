from dataclasses import dataclass
from pathlib import Path
from functools import cached_property
from typing import Optional
from .types import Point, Size
import numpy as np
import cv2

@dataclass(frozen=True)
class Template:
    path: Path
    roi: Optional[tuple[Point, Point]] = None

    @classmethod
    def generate_rotated_templates(
        cls,
        template_img: np.ndarray,
        min_angle: int = -8,
        max_angle: int = 8,
        step: int = 2,
        crop_margin: int = 4,
    ) -> list[tuple[int, np.ndarray]]:
        """生成指定角度范围的旋转模板序列
        
        Args:
            template_img: 原始截取的文字模板
            min_angle: 最小偏转角度（度）
            max_angle: 最大偏转角度（度）
            step: 步长（度）
            crop_margin: 旋转后向内裁切的边距，用于完全消除旋转黑边

        Returns: 
            包含 (angle, template) 的列表
        """
        height, width = template_img.shape[:2]
        center = (width / 2.0, height / 2.0)
        templates = []

        for angle in range(min_angle, max_angle + 1, step):
            # 0 度无需旋转和额外处理
            if angle == 0:
                cropped = template_img[
                    crop_margin : height - crop_margin,
                    crop_margin : width - crop_margin,
                ]
                templates.append((0, cropped))
                continue

            # 1. 计算 2D 旋转矩阵
            rot_mat = cv2.getRotationMatrix2D(center, angle, scale=1.0)

            # 2. 仿射变换，采用 INTER_CUBIC 保证文字边缘平滑
            rotated = cv2.warpAffine(
                template_img,
                rot_mat,
                (width, height),
                flags=cv2.INTER_CUBIC,
                borderMode=cv2.BORDER_CONSTANT,
                borderValue=0,
            )

            # 3. 向内裁切掉边缘产生的黑色角块
            cropped = rotated[
                crop_margin : height - crop_margin,
                crop_margin : width - crop_margin,
            ]
            templates.append((angle, cropped))

        return templates

    @cached_property
    def image(self) -> np.ndarray:
        """首次访问时读取并缓存在实例的__dict__中（兼容 Windows 中文路径）。"""
        path_obj = Path(self.path)
        if not path_obj.is_file():
            raise FileNotFoundError(f"无法读取图片：{self.path}")
        raw = np.fromfile(str(path_obj), dtype=np.uint8)
        img = cv2.imdecode(raw, cv2.IMREAD_COLOR) if raw.size > 0 else None
        if img is None:
            raise FileNotFoundError(f"无法读取图片：{self.path}")
        return np.asarray(img)

    @cached_property
    def rotated_images(self) -> list[tuple[int, np.ndarray]]:
        return self.generate_rotated_templates(self.image)

    @property
    def size(self) -> Size:
        if not isinstance(self.image, list):
            h, w = self.image.shape[0:2]
        else:
            h, w = self.image[0][1].shape[0:2]
        return Size(h, w)


    @property
    def width(self) -> int:
        return self.size.width


    @property
    def height(self) -> int:
        return self.size.height

    def __repr__(self):
        return f"{self.path.stem}"
