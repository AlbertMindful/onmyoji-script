from typing import Protocol, Optional
from dataclasses import dataclass
import numpy as np
from rapidocr_onnxruntime import RapidOCR
from onmyoji.types.types import Point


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
    def recognize(self, image: np.ndarray) -> OcrResult:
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
    
    def find_text(self, target: OcrTarget, screen: np.ndarray) -> Optional[Point]:
        clip = screen[target.roi[0].y: target.roi[1].y, target.roi[0].x: target.roi[1].x]

        if target.roi == (Point(0, 0), Point(0, 0)):
            clip = screen
        result = self.recognize(clip)

        if result is None \
            or target.is_precise and result[0].text != target.text \
            or not target.is_precise and target.text not in result[0].text:
            return None

        dx = result[0].box[2][0] - result[0].box[0][0]
        dy = result[0].box[2][1] - result[0].box[0][1]

        return Point(result[0].box[0][0] + dx // 2, result[0].box[0][1] + dy // 2)


ocr = RapidOcrEngine()