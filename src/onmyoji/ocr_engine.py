from dataclasses import dataclass
from typing import Optional, Protocol

import numpy as np
from rapidocr_onnxruntime import RapidOCR

from onmyoji.types.types import Point, Size


@dataclass(frozen=True)
class OcrResult:
    text: str
    box: tuple[tuple, tuple, tuple, tuple]
    score: float

    def __iter__(self):
        yield self.text
        yield self.box
        yield self.score


@dataclass
class OcrTarget:
    text: Optional[str]
    roi: tuple[Point, Point] = (Point(0, 0), Point(0, 0))
    is_precise: bool = True

    def __iter__(self):
        yield self.text
        yield self.roi
        yield self.is_precise


class OcrEngine(Protocol):
    def recognize(self, image: np.ndarray) -> Optional[list[OcrResult]]:
        ...

    def find_text(self, target: OcrTarget, image: np.ndarray) -> Optional[Point]:
        ...


class RapidOcrEngine:
    def __init__(self) -> None:
        self.ocr = RapidOCR()

    def recognize(self, image: np.ndarray) -> Optional[list[OcrResult]]:
        result, _ = self.ocr(image)
        if result is None:
            return None
        return [OcrResult(box=box, text=text, score=score) for box, text, score in result]

    def find_text_box(
        self, target: OcrTarget, screen: np.ndarray
    ) -> Optional[tuple[Point, Size]]:
        """查找目标文字，返回全屏坐标中心点与文字实际外接矩形尺寸 `Size(height, width)`。"""
        if target.roi == (Point(0, 0), Point(0, 0)):
            clip = screen
            offset_x, offset_y = 0, 0
        else:
            clip = screen[target.roi[0].y : target.roi[1].y, target.roi[0].x : target.roi[1].x]
            offset_x, offset_y = int(target.roi[0].x), int(target.roi[0].y)

        result = self.recognize(clip)
        if (
            not result
            or target.text is None
            or (target.is_precise and result[0].text != target.text)
            or (not target.is_precise and target.text not in result[0].text)
        ):
            return None

        box = result[0].box
        xs = [float(pt[0]) for pt in box]
        ys = [float(pt[1]) for pt in box]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)

        width = max(1, int(round(max_x - min_x)))
        height = max(1, int(round(max_y - min_y)))
        center_x = offset_x + int(round((min_x + max_x) / 2.0))
        center_y = offset_y + int(round((min_y + max_y) / 2.0))
        return Point(center_x, center_y), Size(height=height, width=width)

    def find_text(self, target: OcrTarget, screen: np.ndarray) -> Optional[Point]:
        matched = self.find_text_box(target, screen)
        if matched is None:
            return None
        return matched[0]


ocr = RapidOcrEngine()
