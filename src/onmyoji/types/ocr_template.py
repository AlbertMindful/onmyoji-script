from dataclasses import dataclass
from onmyoji.types.types import Point

@dataclass(frozen=True)
class OcrTemplate:
    roi: tuple[Point, Point]