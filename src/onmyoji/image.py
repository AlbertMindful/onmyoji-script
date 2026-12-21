import numpy as np
from typing import Optional
from onmyoji.types.types import Point
import cv2

def find_image(
        screen: np.ndarray, 
        template: np.ndarray,
        threshold: float = 0.8,
    ) -> Optional[Point]:
        """查找template在screen中相似度最高的位置的中心。"""
        result = cv2.matchTemplate(screen, template, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_pos = cv2.minMaxLoc(result)
        if max_val < threshold:
            return None

        h, w = template.shape[0:2]

        return Point(max_pos[0] + w / 2, max_pos[1] + h / 2)
