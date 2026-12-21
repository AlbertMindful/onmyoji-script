import numpy as np
from typing import Optional
from onmyoji.types.types import Point
import cv2

def find_image(
        screen: np.ndarray,
        template: np.ndarray,
        threshold: float = 0.8,
        roi: Optional[tuple[Point, Point]] = None,
    ) -> Optional[Point]:
        """查找template在screen中相似度最高的位置的中心，支持可选 ROI 裁剪加速。"""
        sh, sw = screen.shape[:2]
        th, tw = template.shape[:2]
        if sh < th or sw < tw:
            return None

        offset_x = 0
        offset_y = 0
        search_region = screen
        if roi is not None:
            x1 = max(0, min(sw, int(roi[0].x)))
            y1 = max(0, min(sh, int(roi[0].y)))
            x2 = max(x1, min(sw, int(roi[1].x)))
            y2 = max(y1, min(sh, int(roi[1].y)))
            if (x2 - x1) >= tw and (y2 - y1) >= th:
                search_region = screen[y1:y2, x1:x2]
                offset_x = x1
                offset_y = y1

        result = cv2.matchTemplate(search_region, template, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_pos = cv2.minMaxLoc(result)
        if max_val < threshold:
            return None

        return Point(offset_x + max_pos[0] + tw / 2, offset_y + max_pos[1] + th / 2)
